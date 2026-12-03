"""Preview and confirmation dialog for content-changing edit plans."""
from __future__ import annotations
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout
from ..edit.session import EditPlan


class EditPlanDialog(QDialog):
    """Shows exactly what an edit will do, and every warning, before anything is applied."""

    def __init__(self, plan: EditPlan, parent=None):
        super().__init__(parent)
        self.setWindowTitle(plan.title)
        lay = QVBoxLayout(self)
        mode = {"native": "In-place edit", "replace": "Remove and replace", "delete-text": "Delete text",
                "image-transform": "Move / resize image", "image-delete": "Delete image",
                "image-replace": "Replace image"}.get(plan.mode, plan.mode)
        head = QLabel(f"<b>{mode}</b>")
        lay.addWidget(head)
        if plan.old_text or plan.new_text:
            lab = QLabel(f"Old:  {plan.old_text}\nNew:  {plan.new_text or '(deleted)'}")
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lab.setWordWrap(True)
            lay.addWidget(lab)
        for n in plan.notes:
            lab = QLabel("• " + n)
            lab.setWordWrap(True)
            lay.addWidget(lab)
        for w in plan.warnings:
            lab = QLabel("⚠ " + w)
            lab.setWordWrap(True)
            lab.setStyleSheet("color: #e0a030;")
            lay.addWidget(lab)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Apply")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
