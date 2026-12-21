// Runs the client's hologram geometry (app/static/parallax.js) over cases given as JSON on stdin and prints
// { near, far } for each (or, for a case with `fit: { zone, r0, r1 }`, the widest full-disc width that clears that
// Mixtape ring; for a case with `ring: true`, the Fit to Ring placement), so tests/test_hologram_box.py can check that client and server agree.
const fs = require("fs");
const vm = require("vm");
const path = require("path");

const ctx = { document: { addEventListener() {} }, $: () => null, console, Math };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "app", "static", "parallax.js"), "utf8"), ctx);
const holoReach = vm.runInContext("holoReach", ctx);
const holoFullDiscFit = vm.runInContext("holoFullDiscFit", ctx);
const tol = vm.runInContext("MIXTAPE_OVERLAP_TOLERANCE_MM", ctx);
const cases = JSON.parse(fs.readFileSync(0, "utf8"));
const clears = ({ zone, r0, r1 }) => (r) => (zone === "inner" ? r.near >= r1 - tol : r.far <= r0 + tol);
const ringPlacement = vm.runInContext("ringPlacement", ctx);
process.stdout.write(JSON.stringify(cases.map((c) => (c.ring ? ringPlacement(c.aspect, c.vertical) : c.fit ? holoFullDiscFit(c.v, c.aspect, clears(c.fit)) : holoReach(c.v, c.aspect)))));
