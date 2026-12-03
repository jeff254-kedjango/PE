// See package.json. Any attempt to decode an image fails loudly rather than pretending to validate it.
module.exports = function sharp() {
  throw new Error('sharp is replaced by a stand-in in dev/bench/twin/m6: image validation is unavailable (the M6 tiles contain no image)');
};
