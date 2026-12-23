"""The burn dialog of the page: the override keeps the picked disc and says the real reason of a refusal."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jsharness import block, func, run  # noqa: E402

STUBS = r"""
let siteAuth = {}; const loadSiteAuth = async () => {}; const authCode = () => "";
const rwBurnNeedsNoApproval = async () => false;
const discChoiceFor = async () => ({ slots: [], selected: 1 });
const syncBurnSpeeds = () => {}; const driveDiscIsCd = () => false; const appSettings = {}; const testBurnOn = () => false;
const outState = { items: [{ id: "a" }] }; const cdCapacityLine = () => null; const plainMediaType = (t) => t || "";
const driveDeviceHtml = () => ""; const attachJob = () => {}; const alert = (t) => { throw new Error(t); };
const dialogs = [];
const confirmDialog = async (o) => { dialogs.push(o); $("#confirm-disc").value = "3"; return true; };
"""


@pytest.mark.parametrize("reason, size_text", [
    ("Disc format mismatch: ISO targets CD-R, but drive holds DVD-R.", "true"),
    ("The disc in the drive is not blank (DVD-R). Insert a blank disc to burn.", "false"),
])
def test_the_override_keeps_the_picked_disc_and_gives_the_real_reason(reason, size_text):
    run(STUBS + f"const reason = {reason!r}; const sizeText = {size_text};" + r"""
    const postBurn = async (f) => {
      calls.push(f);
      const r = calls.length === 1 ? reply({ detail: reason }, 409) : reply({ id: "j", title: "t" });
      return { ...r, headers: { get: () => null } };
    };
    """ + func("overrideDetails") + func("confirmBurn") + block("window.burnItem = async", "\n};") + r"""
    await window.burnItem("a", "a.iso");
    check(calls.length === 2 && calls[1].force_override === "true", "overridden");
    check(calls[0].disc === "3" && calls[1].disc === "3", "the picked disc is sent again: " + JSON.stringify(calls[1]));
    check(dialogs[1].alertHtml.includes(reason), "the reason is shown");
    check(dialogs[1].details.includes("another disc size") === sizeText, "details: " + dialogs[1].details);
    """)
