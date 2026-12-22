// The pinned Studio uses a wildcard host by default and has no CLI host option.
// Override its port configuration before starting it so it stays on this PC.
const {createRequire} = require("node:module");
const {dirname, resolve} = require("node:path");

const cli = resolve("node_modules/@remotion/cli/remotion-cli.js");
const localRequire = createRequire(cli);
const {RenderInternals} = localRequire("@remotion/renderer");
if (typeof RenderInternals?.getPortConfig !== "function") {
  throw new Error("The installed Remotion release is missing its port configuration.");
}
RenderInternals.getPortConfig = () => ({
  host: "127.0.0.1",
  hostsToTry: ["127.0.0.1"],
});
// A loopback-only server has no LAN URL to advertise.
const server = dirname(localRequire.resolve("@remotion/studio-server/package.json"));
require(resolve(server, "dist/get-network-address.js")).getNetworkAddress = () => undefined;
process.argv = [process.execPath, cli, "studio", "index.tsx", "--port", "3010", "--no-open"];
require(cli);
