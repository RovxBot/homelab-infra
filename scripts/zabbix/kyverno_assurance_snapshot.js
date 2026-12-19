// Zabbix 8.0 preprocessing. Persist a bounded canonical snapshot or an
// explicit unknown marker. A sender ACK alone says nothing about its content.
var unknown = '{"schemaVersion":1,"observedAt":0,"status":"unknown","counts":null}';
var keys = [
    'policyInventory', 'policyConfiguration', 'policyReadiness', 'exceptionInventory',
    'exceptionMetadata', 'exceptionDue', 'exceptionExpired'
];
try {
    if (value.length > 512) return unknown;
    var snapshot = JSON.parse(value);
    // Compact JSON with the schema's exact keys. A round trip rejects duplicate
    // keys and noncanonical representations before the parsed values are trusted.
    if (JSON.stringify(snapshot) !== value || Object.keys(snapshot).length !== 4 ||
            snapshot.schemaVersion !== 1) return unknown;
    if (snapshot.status === 'unknown') return unknown;
    var observed = snapshot.observedAt, now = Math.floor(Date.now() / 1000);
    if (!Number.isInteger(observed) || observed <= 0 || observed > now || now - observed > 300 ||
            Math.floor(observed / 3600) !== Math.floor(now / 3600)) return unknown;
    var counts = snapshot.counts;
    if (!counts || Object.keys(counts).length !== keys.length) return unknown;
    var failed = false;
    for (var i = 0; i < keys.length; i++) {
        var key = keys[i], count = counts[key];
        if (!Number.isInteger(count) || count < 0 || count > 100000) return unknown;
        if (key !== 'exceptionDue' && count > 0) failed = true;
    }
    var expected = failed ? 'failed' : counts.exceptionDue > 0 ? 'warning' : 'ok';
    return snapshot.status === expected ? value : unknown;
} catch (error) {
    return unknown;
}
