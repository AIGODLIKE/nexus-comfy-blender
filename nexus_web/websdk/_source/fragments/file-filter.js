  var MIME_FILTER_GLOBS = __NEXUS_MIME_FILTER_GLOBS__;

  function globsForAcceptToken(token) {
    if (Object.prototype.hasOwnProperty.call(MIME_FILTER_GLOBS, token)) { return MIME_FILTER_GLOBS[token]; }
    if (token.charAt(0) === '.') { return token.length > 1 ? ['*' + token] : []; }
    var slash = token.indexOf('/');
    if (slash >= 0) {
      var subtype = token.slice(slash + 1);
      return slash > 0 && /^[a-z0-9][a-z0-9-]*$/.test(subtype) && subtype.indexOf('x-') !== 0 ? ['*.' + subtype] : '*';
    }
    var ext = token.replace(/^\*+\.?/, '');
    return ext ? ['*.' + ext] : (/^\*+$/.test(token) ? '*' : []);
  }

  // Display hint for the native file dialog only; host resource_io.imports.accept enforces policy.
  function globFromAccept(accept, fallback) {
    if (!accept) { return fallback ? globFromAccept(fallback) : '*'; }
    var list = (Array.isArray(accept) ? accept : String(accept).split(/[,;]+/))
      .map(function (token) { return String(token || '').trim().toLowerCase(); }).filter(Boolean);
    if (!list.length) { return fallback ? globFromAccept(fallback) : '*'; }
    var parts = [];
    for (var i = 0; i < list.length; i += 1) {
      var matched = globsForAcceptToken(list[i]);
      if (matched === '*') { return '*'; }
      matched.forEach(function (glob) { if (parts.indexOf(glob) < 0) { parts.push(glob); } });
    }
    return parts.join(';') || '*';
  }
