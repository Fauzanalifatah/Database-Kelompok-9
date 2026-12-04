(() => {
    const widget = document.getElementById("chatbot-widget");
    if (!widget) return;

    const launcher = widget.querySelector(".chatbot-launcher");
    const panel = widget.querySelector(".chatbot-panel");
    const closeButton = widget.querySelector(".chatbot-close");
    const messages = widget.querySelector(".chatbot-messages");
    const form = widget.querySelector(".chatbot-form");
    const input = widget.querySelector(".chatbot-input");
    const sendButton = widget.querySelector(".chatbot-send");
    const csrfInput = form.querySelector("[name=csrfmiddlewaretoken]");
    const conversation = [];
    let isSending = false;

    function appendMessage(role, text, isError) {
        const message = document.createElement("div");
        message.className = `chatbot-message chatbot-message-${role}`;
        if (isError) message.classList.add("chatbot-message-error");
        message.textContent = text;
        messages.appendChild(message);
        messages.scrollTop = messages.scrollHeight;
        return message;
    }

    function setOpen(isOpen) {
        widget.classList.toggle("is-open", isOpen);
        launcher.setAttribute("aria-expanded", String(isOpen));
        panel.setAttribute("aria-hidden", String(!isOpen));
        if (isOpen) input.focus();
    }

    launcher.addEventListener("click", () => {
        setOpen(!widget.classList.contains("is-open"));
    });

    closeButton.addEventListener("click", () => setOpen(false));

    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && widget.classList.contains("is-open")) {
            setOpen(false);
            launcher.focus();
        }
    });

    if (widget.dataset.enabled !== "true") {
        appendMessage(
            "assistant",
            "Asisten belum tersedia. Silakan hubungi admin toko melalui WhatsApp.",
            true
        );
    }

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (isSending) return;

        const message = input.value.trim();
        if (!message) return;
        if (widget.dataset.enabled !== "true") {
            appendMessage(
                "assistant",
                "Asisten belum tersedia. Silakan hubungi admin toko melalui WhatsApp.",
                true
            );
            return;
        }

        isSending = true;
        input.value = "";
        sendButton.disabled = true;
        appendMessage("user", message);
        const pendingMessage = appendMessage(
            "assistant",
            "Sedang menyiapkan jawaban..."
        );

        try {
            const response = await fetch(widget.dataset.endpoint, {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": csrfInput.value,
                },
                body: JSON.stringify({
                    message,
                    history: conversation.slice(-8),
                }),
            });
            let result;
            try {
                result = await response.json();
            } catch {
                throw new Error("Respons chatbot tidak dapat dibaca.");
            }
            if (!response.ok) {
                throw new Error(
                    result.error || "Chatbot gagal memproses pesan."
                );
            }
            if (typeof result.reply !== "string" || !result.reply.trim()) {
                throw new Error("Chatbot tidak memberikan jawaban.");
            }

            pendingMessage.remove();
            appendMessage("assistant", result.reply);
            conversation.push(
                { role: "user", content: message },
                { role: "assistant", content: result.reply }
            );
            if (conversation.length > 8) conversation.splice(0, conversation.length - 8);
        } catch (error) {
            pendingMessage.remove();
            appendMessage(
                "assistant",
                error.message || "Chatbot gagal terhubung. Silakan coba lagi.",
                true
            );
        } finally {
            isSending = false;
            sendButton.disabled = false;
            input.focus();
        }
    });
})();
