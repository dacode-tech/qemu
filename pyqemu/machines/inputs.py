# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.inputs: board input signals (buttons, jumpers, switches)
as a Python peripheral (``qemu:U472``, D89 1A).

A board's push button or strap is an electrical level on a SoC pin
that no SoC device drives: `BoardInputs` drives it.  The peripheral has
no MMIO region; it has one IRQ output per input (at most `MAX_INPUTS`),
which the machine links to the input pin of a GPIO port model (for the
STM32MP157, the ``inputs`` of `pyqemu.machines.stm32mp157.soc_ir`).
Each input is released or asserted (pressed); an active-low input (a
button to ground with a pull-up) reads high while released and low
while asserted, an active-high one the reverse.  The levels are driven
at every reset (the hold phase, U388: re-driven after it), so a pin
reads its released level from the first instruction.

``pressed`` (init) lists the inputs held asserted from construction,
e.g. a boot-mode button held while the board powers up.  At run time
`BoardInputs.press`/`release`/`set_asserted` change an input's state;
like every IRQ level a Python peripheral sets outside a callback, the
new level reaches the pin when the device's next callback returns
(this peripheral has no register, so: its next reset, e.g. a button
held through a reset), not at once.  An immediate host-side press
needs a commit trigger the peripheral API does not have yet (debt).

Pure Python, no module-level mutable state (D1): the input table is
the instance's.  Not migratable (D4, as every Python peripheral).
"""

import re

from ..peripheral import Peripheral

__all__ = ('BoardInputs', 'MAX_INPUTS', 'inputs_init')

#: the most inputs one `BoardInputs` drives (its IRQ outputs)
MAX_INPUTS = 16
_NAME = re.compile(r'[a-z][a-z0-9_]{0,31}\Z')


def inputs_init(inputs, pressed=()) -> dict:
    """
    The `BoardInputs` IR init values (``python.init``) of ``inputs``, a
    sequence of ``(name, active_low)`` in output order, and ``pressed``,
    the names asserted from construction: ``{'inputs': 'name:1,...',
    'pressed': 'name,...'}``.  ValueError (or TypeError) for what
    `BoardInputs` refuses.
    """
    init = {'inputs': ','.join(f'{n}:{int(bool(al))}' for n, al in inputs),
            'pressed': ','.join(pressed)}
    BoardInputs(**init)
    return init


class BoardInputs(Peripheral):
    """
    The input signals of a board (module doc).  ``inputs`` is the
    comma-separated ``name:active_low`` records (``active_low`` 0 or 1),
    in output order (output n drives input n); ``pressed`` the
    comma-separated names asserted from construction.
    """

    REGIONS = ()
    IRQ_OUTPUTS = MAX_INPUTS

    def __init__(self, inputs: str = '', pressed: str = ''):
        if not isinstance(inputs, str) or not isinstance(pressed, str):
            raise TypeError('BoardInputs inputs and pressed are str')
        names, low = [], []
        for rec in inputs.split(',') if inputs else ():
            name, _sep, al = rec.partition(':')
            if not _NAME.match(name) or al not in ('0', '1') or \
                    name in names:
                raise ValueError(f'BoardInputs inputs: bad record {rec!r}')
            names.append(name)
            low.append(al == '1')
        if len(names) > MAX_INPUTS:
            raise ValueError(f'BoardInputs: {len(names)} inputs, at most '
                             f'{MAX_INPUTS}')
        held = pressed.split(',') if pressed else []
        for name in held:
            if name not in names:
                raise ValueError(f'BoardInputs pressed: no input {name!r}')
        self._names = tuple(names)
        self._active_low = tuple(low)
        self._asserted = [n in held for n in names]

    @property
    def names(self) -> tuple:
        """The input names, in output order."""
        return self._names

    def _index(self, name: str) -> int:
        try:
            return self._names.index(name)
        except ValueError:
            raise KeyError(f'no board input {name!r}') from None

    def asserted(self, name: str) -> bool:
        """Whether the input ``name`` is asserted (pressed)."""
        return self._asserted[self._index(name)]

    def level(self, name: str) -> bool:
        """The electrical level the input ``name`` drives now."""
        n = self._index(name)
        return self._asserted[n] != self._active_low[n]

    def set_asserted(self, name: str, asserted: bool) -> None:
        """Assert or release the input ``name`` (module doc: the level
        reaches the pin at the device's next callback)."""
        n = self._index(name)
        self._asserted[n] = bool(asserted)
        self._drive()

    def press(self, name: str) -> None:
        """`set_asserted` (``name``, True)."""
        self.set_asserted(name, True)

    def release(self, name: str) -> None:
        """`set_asserted` (``name``, False)."""
        self.set_asserted(name, False)

    def _drive(self) -> None:
        handle = self.handle
        if handle is None:
            return
        for n, name in enumerate(self._names):
            handle.set_irq(n, self.level(name))

    def reset(self, kind) -> None:
        """Drive every input at its current state's level."""
        self._drive()
