// Runs the client's picture geometry (app/static/parallax.js) over cases given as JSON on stdin, so
// tests/test_hologram_box.py and tests/test_picture_fit.py can check that client and server agree. A case is one of
// { v, aspect } (holoReach), { ring: true, aspect, vertical } (ringPlacement) or, with space: [bands, rim, estimated],
// { fit: v, aspect } (fitHologram), { placed: {...} } (fitPlaced) and { frames, aspect } (zoetropeReach).
const fs = require("fs");
const vm = require("vm");
const path = require("path");

const ctx = { document: { addEventListener() {} }, $: () => null, console, Math };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "app", "static", "parallax.js"), "utf8"), ctx);
const { holoReach, ringPlacement, freeSpace, fitHologram, fitPlaced, zoetropeReach } = ctx;
const cases = JSON.parse(fs.readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(cases.map((c) => {
  if (c.ring) return ringPlacement(c.aspect, c.vertical);
  if (!c.space) return holoReach(c.v, c.aspect);
  const space = freeSpace(...c.space);
  if (c.fit) return fitHologram(space, c.fit, c.aspect);
  if (c.placed) return fitPlaced(space, { ...c.placed, maxWidth: c.placed.maxWidth || Infinity });
  return zoetropeReach(c.frames, c.aspect, space);
})));
