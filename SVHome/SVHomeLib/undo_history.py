"""Undo/redo history shared by the SimVascular modules."""

import qt
import slicer


def set_slicer_undo_shortcut_enabled(enabled: bool) -> None:
    """Gives Slicer's Edit > Undo action its Ctrl+Z shortcut back, or takes it away while a module binds
    Ctrl+Z to its own undo, since two shortcuts with the same key make both ambiguous and neither fires."""
    undoAction = slicer.util.mainWindow().findChild(qt.QAction, "EditUndoAction")
    undoAction.setShortcut(qt.QKeySequence("Ctrl+Z" if enabled else ""))


class UndoHistory:
    """Bounded undo/redo history of one object's state.

    `snapshot()` returns the object's current state as an equality-comparable value, and
    `restore(state)` applies one. A step is recorded after each edit by comparing the current state to
    the baseline, the state as of the last recorded step, so an edit that changes nothing adds no step.
    """

    def __init__(self, snapshot, restore, depth: int = 6) -> None:
        self._snapshot = snapshot
        self._restore = restore
        self._depth = depth
        self._undoStack = []
        self._redoStack = []
        self._baseline = None

    def reset(self) -> None:
        """Takes the current state as the baseline the next recorded edit is compared to."""
        self._baseline = self._snapshot()

    def record(self) -> None:
        """Records an undo step, to be called after any edit. Invalidates the redo history."""
        state = self._snapshot()
        if self._baseline is not None and state != self._baseline:
            self._push(self._undoStack, self._baseline)
            self._redoStack.clear()
        self._baseline = state

    def canUndo(self) -> bool:
        return bool(self._undoStack)

    def canRedo(self) -> bool:
        return bool(self._redoStack)

    def undo(self):
        """Restores the state before the last recorded edit. Returns what `restore` returns."""
        return self._step(self._undoStack, self._redoStack)

    def redo(self):
        """Re-applies the most recently undone edit. Returns what `restore` returns."""
        return self._step(self._redoStack, self._undoStack)

    def _step(self, fromStack: list, toStack: list):
        if not fromStack:
            return None
        state = fromStack.pop()
        self._push(toStack, self._baseline)
        result = self._restore(state)
        self._baseline = state
        return result

    def _push(self, stack: list, state) -> None:
        stack.append(state)
        if len(stack) > self._depth:
            stack.pop(0)
