// Runs the client's hologram geometry (app/static/parallax.js) over cases given as JSON on stdin and prints
// { near, far } for each, so tests/test_hologram_box.py can check that client and server agree.
const fs = require("fs");
const vm = require("vm");
const path = require("path");

const ctx = { document: { addEventListener() {} }, $: () => null, console, Math };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "app", "static", "parallax.js"), "utf8"), ctx);
const holoReach = vm.runInContext("holoReach", ctx);
const cases = JSON.parse(fs.readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(cases.map((c) => holoReach(c.v, c.aspect))));
