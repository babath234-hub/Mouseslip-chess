/* Stockfish 19 lite, single-threaded browser worker.
   The engine JS and WASM are served by this site to avoid third-party CDN
   availability, browser extensions, and cross-origin loading failures. */
self.Module = self.Module || {};
self.Module.locateFile = function (path) {
    if (String(path).toLowerCase().endsWith(".wasm")) {
        return "/static/stockfish-worker.wasm";
    }
    return "/static/" + path;
};

importScripts("/static/stockfish-engine.js");
