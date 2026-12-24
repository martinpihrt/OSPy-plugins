document.addEventListener('DOMContentLoaded', function () {
    'use strict';
    document.querySelectorAll('#mcpServer .mcpClient').forEach(function (row) {
        const token = row.querySelector('.mcpToken');
        row.querySelector('.mcpReveal').addEventListener('click', function () {
            token.type = token.type === 'password' ? 'text' : 'password';
        });
        row.querySelector('.mcpCopy').addEventListener('click', async function () {
            try {
                await navigator.clipboard.writeText(token.value);
            } catch (error) {
                token.type = 'text';
                token.focus();
                token.select();
            }
        });
    });
});
