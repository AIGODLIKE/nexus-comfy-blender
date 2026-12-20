  function unwrapOperation(envelope) {
    if (envelope && typeof envelope === 'object' && Object.prototype.hasOwnProperty.call(envelope, 'result')) {
      return envelope.result === undefined ? null : envelope.result;
    }
    return envelope;
  }

  function toBytes(buffer) {
    if (buffer instanceof root.ArrayBuffer) { return new root.Uint8Array(buffer); }
    if (buffer && root.ArrayBuffer && root.ArrayBuffer.isView(buffer)) {
      return new root.Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
    }
    return new root.Uint8Array(0);
  }
