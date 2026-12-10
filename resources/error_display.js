(() => {
    const errors = () => document.body.querySelectorAll(":scope > .py-error");

    function trimErrors() {
        const messages = errors();
        for (let i = 0; i < messages.length - 5; i++) {
            messages[i].remove();
        }
    }

    window.clearPyScriptErrors = () => {
        errors().forEach(message => message.remove());
    };

    new MutationObserver(trimErrors).observe(document.body, { childList: true });
    trimErrors();
})();
