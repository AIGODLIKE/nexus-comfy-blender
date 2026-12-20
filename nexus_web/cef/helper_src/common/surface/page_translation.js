// Runs only in the helper's isolated world. Values from the host are data.
function pageTranslation(request) {
    "use strict";
    const html = "http://www.w3.org/1999/xhtml";
    function remoteDocument() {
        const host = location.hostname.toLowerCase().replace(/\.$/, "");
        const local = !host || host === "localhost" || host.endsWith(".localhost") ||
            /^127\./.test(host) || host === "[::1]" || host.startsWith("[::ffff:");
        return !local && location.protocol === "https:" && !location.username &&
            !location.password && location.port !== "0" && location.href.length <= 2048;
    }
    if (window !== top || !remoteDocument() || document.contentType !== "text/html" ||
        !document.body || !navigation.currentEntry) return {status: "unavailable"};

    const stateKey = "__nexusPageTranslation";
    if (!globalThis[stateKey]) {
        const encoder = new TextEncoder();
        const bytes = value => encoder.encode(value).length;
        const excluded = "form,input,textarea,select,button,option,datalist,script,style," +
            "template,noscript,code,pre,kbd,samp,iframe,object,embed,canvas,[hidden],[inert]," +
            '[aria-hidden="true" i],[role="textbox"],[role="searchbox"],[role="combobox"]';
        // The ledger belongs to this Document, including across page-cache suspension.
        const ledger = new Map();
        let token = crypto.randomUUID();
        let entry = navigation.currentEntry.id;
        let route = location.href;
        let body = document.body;
        let active = null;
        let ledgerBytes = 0;

        function eligible(node) {
            const parent = node.parentElement;
            if (!parent || !node.isConnected || node.ownerDocument !== document ||
                !document.body.contains(parent) || parent.namespaceURI !== html ||
                parent.isContentEditable || document.designMode === "on" ||
                !parent.translate || parent.closest(excluded)) return false;
            return rendered(node, parent);
        }

        function rendered(node, parent) {
            let box = parent;
            while (box && getComputedStyle(box).display === "contents") box = box.parentElement;
            if (!box || !box.checkVisibility({opacityProperty: true, visibilityProperty: true}) ||
                getComputedStyle(parent).visibility !== "visible") return false;
            const range = document.createRange();
            range.selectNodeContents(node);
            return Array.from(range.getClientRects()).some(rect => rect.width > 0 && rect.height > 0);
        }

        function matches(item, value) {
            return item.node.parentNode === item.parent && item.node.previousSibling === item.before &&
                item.node.nextSibling === item.after && item.node.data === value &&
                item.node.ownerDocument === document && item.node.isConnected;
        }

        function restore() {
            active = null;
            let restored = 0;
            for (const item of ledger.values()) {
                if (item.node.isConnected && item.node.ownerDocument === document && item.node.data === item.translation) {
                    item.node.data = item.original;
                    restored++;
                }
            }
            const skipped = ledger.size - restored;
            ledger.clear();
            ledgerBytes = 0;
            return {status: "restored", restored, skipped};
        }

        function invalidate() {
            restore();
            token = crypto.randomUUID();
            route = location.href;
            body = document.body;
            entry = navigation.currentEntry?.id;
        }
        addEventListener("pagehide", invalidate, true);
        navigation.addEventListener("currententrychange", invalidate);
        function routeChanged() {
            return body !== document.body || route !== location.href || entry !== navigation.currentEntry?.id;
        }
        function begin(command) {
            if (active || ledger.size) return {status: "busy"};
            active = {task: command.task, walker: document.createTreeWalker(document.body,
                NodeFilter.SHOW_ALL), visited: 0, next: 0, batch: new Map(), done: false, partial: false, fragment: null};
            return collect();
        }
        function dispatch(command) {
            if (routeChanged()) invalidate();
            if (command.op === "identify") return {status: "ready", document: token};
            if (command.document !== token) return {status: "stale"};
            if (command.op === "restore") return restore();
            if (command.op === "begin") return begin(command);
            if (!active || active.task !== command.task) return {status: "stale"};
            if (command.op === "cancel") {
                active = null;
                return {status: "cancelled"};
            }
            if (command.op === "apply") return apply(command.rows);
            if (command.op === "next") return collect();
            return {status: "invalid"};
        }

        function nextFragment() {
            const node = active.walker.nextNode();
            if (!node) { active.done = true; return null; }
            active.visited++;
            if (node.nodeType !== Node.TEXT_NODE || ledger.has(node)) return null;
            if (node.length > 32768) { active.partial = true; return null; }
            const original = node.data;
            if (!original.trim() || !eligible(node)) return null;
            const parts = bytes(JSON.stringify(original)) <= 1500 ? [original] :
                original.match(/.{1,220}(?:\s|$)|.{1,220}/gsu);
            return {node, original, parent: node.parentNode, before: node.previousSibling, after: node.nextSibling,
                parts, values: parts.map(part => part.trim() ? undefined : part), index: 0};
        }

        function nextRow() {
            const item = active.fragment ?? nextFragment();
            if (!item) return null;
            if (!matches(item, item.original) || !eligible(item.node)) { active.fragment = null; return null; }
            const index = item.index++;
            active.fragment = item.index < item.parts.length ? item : null;
            const text = item.parts[index].trim();
            if (!text) return null;
            const id = ++active.next;
            active.batch.set(id, {item, index});
            return {id, text};
        }

        function exhausted() {
            return active.visited >= 20000 || ledger.size >= 2048 || ledgerBytes >= 512 * 1024;
        }

        function collect() {
            if (active.batch.size) return {status: "busy"};
            const rows = [];
            let encoded = 0;
            const until = performance.now() + 5;
            while (!active.done && rows.length < 16 && encoded < 3000 && performance.now() < until) {
                if (exhausted()) { active.partial = true; active.done = true; break; }
                const row = nextRow();
                if (row) { rows.push(row); encoded += bytes(JSON.stringify(row)); }
            }
            if (!rows.length && active.done) {
                const status = active.partial ? "partial" : "complete";
                active = null;
                return {status};
            }
            return {status: rows.length ? "batch" : "more", rows};
        }

        function validRows(rows) {
            if (!Array.isArray(rows) || !rows.length || rows.length !== active.batch.size) {
                return false;
            }
            const ids = new Set();
            for (const row of rows) {
                if (!row || !active.batch.has(row.id) || ids.has(row.id) ||
                    typeof row.text !== "string" || !row.text.trim() || bytes(row.text) > 4096) {
                    return false;
                }
                ids.add(row.id);
            }
            return true;
        }

        function applyRow(id, text) {
            const {item, index} = active.batch.get(id);
            if (!matches(item, item.original) || !eligible(item.node)) return "skipped";
            item.values[index] = item.parts[index].replace(/^(\s*)[\s\S]*?(\s*)$/,
                (_, left, right) => left + text.trim() + right);
            if (item.values.includes(undefined)) return "buffered";
            const translation = item.values.join("");
            const cost = bytes(item.original) + bytes(translation);
            if (ledger.size >= 2048 || ledgerBytes + cost > 512 * 1024) return "partial";
            ledger.set(item.node, {node: item.node, original: item.original, parent: item.parent,
                before: item.before, after: item.after, translation});
            ledgerBytes += cost;
            item.node.data = translation;
            return "written";
        }

        function apply(rows) {
            if (!validRows(rows)) { active = null; return {status: "invalid"}; }
            let written = 0, skipped = 0;
            for (const {id, text} of rows) {
                const outcome = applyRow(id, text);
                if (outcome === "written") written++;
                if (outcome === "skipped") skipped++;
                if (outcome === "partial") { active = null; return {status: "partial", written, skipped}; }
            }
            active.batch.clear();
            return {status: "applied", written, skipped};
        }
        Object.defineProperty(globalThis, stateKey, {value: dispatch});
    }
    return globalThis[stateKey](request);
}
