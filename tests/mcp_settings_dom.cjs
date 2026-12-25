const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
    constructor() { this.events = {}; this.dataset = {}; this.scrollHeight = 0; this.scrollTop = 0; this.clientHeight = 0; }
    addEventListener(name, callback) { this.events[name] = callback; }
    setAttribute() {}
}
async function main() {
    const root = new Element();
    const token = {type: 'password', value: 'test-only-token'};
    const reveal = new Element(), copy = new Element();
    const fixed = {querySelector: selector => ({'.mcpToken': token, '.mcpReveal': reveal, '.mcpCopy': copy}[selector] || null)};
    const oauth = {querySelector: () => null};
    root.querySelectorAll = () => [fixed, oauth];
    root.dataset = {statusUrl: '/status.json', readyText: 'Ready', installText: 'Install', installingText: 'Installing'};
    const elements = new Map([['mcpServer', root]]);
    let ready, fetches = 0, confirmations = 0, allow = false, copied;
    globalThis.document = {
        addEventListener: (name, callback) => { ready = callback; },
        getElementById: id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); }
    };
    globalThis.window = {
        setTimeout: () => 1, clearTimeout() {}, addEventListener() {},
        confirm: text => { assert.equal(text, 'Confirm deletion'); confirmations++; return allow; }
    };
    Object.defineProperty(globalThis, 'navigator', {configurable: true, value: {clipboard: {writeText: async value => { copied = value; }}}});
    globalThis.fetch = async () => {
        fetches++;
        return {ok: true, json: async () => ({message: 'Running', listener: '127.0.0.1:8765/mcp', client_count: 1,
            missing: [], listener_present: false, installation: {active: false, output: [], message: 'Ready'}})};
    };
    vm.runInThisContext(fs.readFileSync(process.argv[2], 'utf8'), {filename: process.argv[2]});
    ready();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(fetches, 1, 'OAuth rows must not abort initial status polling');
    assert.equal(elements.get('mcpInstallMessage').textContent, 'Ready');
    reveal.events.click();
    assert.equal(token.type, 'text');
    await copy.events.click();
    assert.equal(copied, token.value);
    for (const action of ['oauth_delete_grant', 'oauth_delete_client']) {
        for (const answer of [false, true]) {
            allow = answer;
            let prevented = false;
            root.events.submit({submitter: {value: action, dataset: {confirm: 'Confirm deletion'}}, preventDefault: () => { prevented = true; }});
            assert.equal(prevented, !answer);
        }
    }
    root.events.submit({submitter: {value: 'oauth_permissions', dataset: {}}, preventDefault: () => { throw Error('Save must not be cancelled'); }});
    assert.equal(confirmations, 4);
    console.log('Mixed fixed-token/OAuth rows, polling, token controls and deletion confirmation passed.');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
