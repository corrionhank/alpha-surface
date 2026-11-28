"""Smoke test for the NDX fair value page on the synthetic provider: it renders the board and the
contract panel, and a click on a put cell prices that put."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

from alphasurface.config import REPO_ROOT

PAGE = str(REPO_ROOT / "src" / "alphasurface" / "present" / "ndx_pricer.py")


def _title(at, text: str) -> bool:
    return any(f'panel-title">{text}<' in m.value for m in at.markdown)


def test_board_renders_and_follows_the_selected_cell():
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.run()
    assert not at.exception
    expiry = at.selectbox(key="ndx_expiry").value
    board = at.dataframe[0].value
    assert len(board) == 41  # 20 strikes either side of the forward, plus the nearest
    assert board["call_fair"].notna().any() and board["put_fair"].notna().any()
    assert _title(at, f"NDX {board['strike'].iloc[20]:g} call, {expiry}")  # nearest the forward

    pick = board["strike"].iloc[23]
    at.session_state[f"ndx-{expiry}-20"] = {
        "selection": {"rows": [], "columns": [], "cells": [(23, "put_fair")]}
    }
    at.run()
    assert not at.exception
    assert _title(at, f"NDX {pick:g} put, {expiry}")

    at.segmented_control(key="ndx_strikes").set_value("10").run()
    assert not at.exception and len(at.dataframe[0].value) == 21
