document.addEventListener('DOMContentLoaded', function () {
    'use strict';
    const root = document.getElementById('mcpServer');
    if (!root) return;
    const form = document.getElementById('mcpInstallForm');
    const button = document.getElementById('mcpInstallButton');
    const output = document.getElementById('mcpInstallOutput');
    const errorBox = document.getElementById('mcpLiveError');
    let timer = null;
    let stopped = false;
    let polling = false;
    let submitting = false;
    let lastState = null;

    function showError(message) {
        errorBox.textContent = message || '';
        errorBox.hidden = !message;
    }

    function render(state) {
        lastState = state;
        const job = state.installation;
        document.getElementById('mcpServerState').textContent = state.message;
        document.getElementById('mcpEndpoint').textContent = state.listener;
        document.getElementById('mcpClientCount').textContent = state.client_count;
        document.getElementById('mcpMissingSummary').textContent = state.missing.length ? state.missing.join(', ') : root.dataset.readyText;
        document.getElementById('mcpMissingList').textContent = state.missing.length ? state.missing.join(', ') : root.dataset.readyText;
        document.getElementById('mcpInstallMessage').textContent = job.message;
        const follow = output.scrollHeight - output.scrollTop - output.clientHeight < 40;
        output.textContent = job.output.join('\n');
        if (follow) output.scrollTop = output.scrollHeight;
        button.disabled = submitting || job.active || state.listener_present || !state.missing.length;
        button.textContent = job.active || submitting ? root.dataset.installingText : root.dataset.installText;
        form.setAttribute('aria-busy', job.active || submitting ? 'true' : 'false');
    }

    function schedule(delay) {
        window.clearTimeout(timer);
        if (!stopped) timer = window.setTimeout(poll, delay);
    }

    async function poll() {
        if (polling || stopped) return;
        polling = true;
        try {
            const response = await fetch(root.dataset.statusUrl, {
                credentials: 'same-origin', cache: 'no-store', redirect: 'error',
                headers: {'Accept': 'application/json'}
            });
            if (!response.ok) throw new Error(root.dataset.failedText);
            render(await response.json());
            showError('');
        } catch (error) {
            showError(root.dataset.failedText);
        } finally {
            polling = false;
            schedule(lastState && lastState.installation.active ? 1000 : 5000);
        }
    }

    form.addEventListener('submit', async function (event) {
        event.preventDefault();
        if (submitting || button.disabled) return;
        submitting = true;
        button.disabled = true;
        button.textContent = root.dataset.installingText;
        form.setAttribute('aria-busy', 'true');
        showError('');
        try {
            const response = await fetch(form.dataset.installUrl, {
                method: 'POST', credentials: 'same-origin', redirect: 'error',
                headers: {'Accept': 'application/json', 'Content-Type': 'application/x-www-form-urlencoded'},
                body: new URLSearchParams(new FormData(form)).toString()
            });
            const state = await response.json();
            if (!response.ok) throw new Error(state.error || root.dataset.failedText);
            render(state);
        } catch (error) {
            showError(error.message || root.dataset.failedText);
        } finally {
            submitting = false;
            if (lastState) render(lastState);
            else { button.disabled = false; button.textContent = root.dataset.installText; form.setAttribute('aria-busy', 'false'); }
            schedule(500);
        }
    });

    root.addEventListener('submit', function (event) {
        const action = event.submitter;
        if (action && action.dataset.confirm && !window.confirm(action.dataset.confirm)) {
            event.preventDefault();
        }
    });

    root.querySelectorAll('.mcpClient').forEach(function (row) {
        const token = row.querySelector('.mcpToken');
        const reveal = row.querySelector('.mcpReveal');
        const copy = row.querySelector('.mcpCopy');
        if (token && reveal) reveal.addEventListener('click', function () {
            token.type = token.type === 'password' ? 'text' : 'password';
        });
        if (token && copy) copy.addEventListener('click', async function () {
            try { await navigator.clipboard.writeText(token.value); }
            catch (error) { token.type = 'text'; token.focus(); token.select(); }
        });
    });
    window.addEventListener('pagehide', function () { stopped = true; window.clearTimeout(timer); });
    poll();
});
