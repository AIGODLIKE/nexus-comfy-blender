(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.__NEXUS_ADAPTER_GLOBAL__ = factory();
  }
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
