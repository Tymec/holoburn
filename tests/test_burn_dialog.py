"""The burn dialog of the page: the override keeps the picked disc and says the real reason of a refusal."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jsharness import block, func, run  # noqa: E402

STUBS = r"""
let siteAuth = {}; const loadSiteAuth = async () => {}; const authCode = () => "";
const rwBurnNeedsNoApproval = async () => false;
const ensureSimulationAck = async () => true;
const discChoiceFor = async () => ({ slots: [], selected: 1 });
const syncBurnSpeeds = () => {}; const driveDiscIsCd = () => false; const appSettings = {}; const testBurnOn = () => false;
const outState = { items: [{ id: "a" }] }; const cdCapacityLine = () => null; const plainMediaType = (t) => t || "";
const driveDeviceHtml = () => ""; const attachJob = () => {}; const alert = (t) => { throw new Error(t); };
const showFailed = async (res) => { throw new Error((await res.json()).detail); };
const outThumb = () => "", outKind = () => "", fmtBytes = () => "";
const dialogs = [];
const confirmDialog = async (o) => { dialogs.push(o); $("#confirm-disc").value = "3"; return true; };
"""


@pytest.mark.parametrize("reason, mark", [
    ("Disc format mismatch: ISO targets CD-R, but drive holds DVD-R.", "override"),
    ("The disc in the drive is not blank (DVD-R). Insert a blank disc to burn.", None),
    ("No disc detected in optical drive.", None),
])
def test_only_a_marked_refusal_offers_the_override(reason, mark):
    run(STUBS + f"const reason = {reason!r}; const mark = {json.dumps(mark)};" + r"""
    const postBurn = async (f) => {
      calls.push(f);
      const refused = calls.length === 1;
      const r = refused ? reply({ detail: reason }, 409) : reply({ id: "j", title: "t" });
      return { ...r, headers: { get: (h) => (refused && h === "X-HoloBurn-Burn" ? mark : null) } };
    };
    """ + func("audioCdText") + func("confirmBurn") + func("pickedBurnEngine") + block("window.burnItem = async", "\n};") + r"""
    let shown = "";
    try { await window.burnItem("a", "a.iso"); } catch (e) { shown = e.message; }
    if (mark) {
      check(calls.length === 2 && calls[1].force_override === "true", "overridden: " + shown);
      check(calls[0].disc === "3" && calls[1].disc === "3", "the picked disc is sent again: " + JSON.stringify(calls[1]));
      check(dialogs[1].alertHtml.includes(reason), "the reason is shown");
      check(dialogs[1].details.includes("another disc size"), "details: " + dialogs[1].details);
    } else {
      check(calls.length === 1 && dialogs.length === 1, "no override offered: " + JSON.stringify(dialogs));
      check(shown === reason, "the reason is shown: " + shown);
    }
    """)
