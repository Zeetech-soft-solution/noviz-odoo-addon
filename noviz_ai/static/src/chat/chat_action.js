/** @odoo-module **/
/* Noviz AI chat for Odoo: the same behaviour and look as the Noviz AI chat in
 * ERPNext and Business Central. The page talks to this module's routes
 * (/noviz_ai/send, /noviz_ai/next_page, /noviz_ai/continue); every data call then runs inside
 * Odoo as the signed-in user. */
import { Component, onMounted, onWillUnmount, signal, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { rpc } from "@web/core/network/rpc";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { createSupportView } from "./support_view";

const THINKING_STAGES = [
    "Thinking…",
    "Fetching your Odoo data…",
    "Reasoning over the results…",
    "Checking the numbers…",
    "Putting your answer together…",
];

const LOGO_SVG =
    '<svg class="nz-logo" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9z"/>' +
    '<path d="M19 15l.8 1.9 1.9.8-1.9.8L19 20.4l-.8-1.9-1.9-.8 1.9-.8z"/></svg>';

function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
}

function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

function inline(s) {
    return s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/`([^`]+)`/g, "<code>$1</code>");
}

// Small, safe markdown: escape first, then **bold**, `code`, bullets, line breaks.
function renderMarkdown(text) {
    const out = [];
    let inList = false;
    for (const line of escapeHtml(text || "").split(/\r?\n/)) {
        const m = line.match(/^\s*[-*]\s+(.*)$/);
        if (m) {
            if (!inList) { out.push("<ul>"); inList = true; }
            out.push("<li>" + inline(m[1]) + "</li>");
        } else {
            if (inList) { out.push("</ul>"); inList = false; }
            if (line.trim() !== "") out.push("<p>" + inline(line) + "</p>");
        }
    }
    if (inList) out.push("</ul>");
    return out.join("");
}

// The relay's HTML (tables, cards, charts) is server-rendered and escaped;
// scripts and inline event handlers are still stripped before showing it.
function sanitize(html) {
    const tpl = document.createElement("template");
    tpl.innerHTML = html || "";
    tpl.content.querySelectorAll("script, iframe, object, embed").forEach((n) => n.remove());
    tpl.content.querySelectorAll("*").forEach((n) => {
        for (const a of Array.from(n.attributes)) {
            if (/^on/i.test(a.name)) n.removeAttribute(a.name);
            if ((a.name === "href" || a.name === "src") && /^\s*javascript:/i.test(a.value)) n.removeAttribute(a.name);
        }
    });
    return tpl.innerHTML;
}

function errorText(err) {
    return (err && err.data && err.data.message) || (err && err.message) || "Something went wrong. Please try again.";
}

/** Builds the chat inside `container`; `openRecord(doctype, id)` opens a record's form. */
function createChat(container, openRecord) {
    let list, input, sendBtn, newBtn, plusBtn, menu;
    const MENU_ICONS = { approvals: "⏳", mail: "✉️", notifications: "🔔" };
    let busy = false;
    let stopThinking = null;
    let lastTurnId = null;

    const scrollDown = () => { list.scrollTop = list.scrollHeight; };

    function addBubble(cls, html) {
        const b = el("div", "nz-msg " + cls);
        b.innerHTML = html;
        list.appendChild(b);
        scrollDown();
        return b;
    }

    // The answer bubble starts as a staged "thinking" indicator; the stages are
    // the phases a question really passes through, shown on a timer.
    function startThinking() {
        const bubble = addBubble("nz-agent nz-pending", "");
        const wrap = el("span", "nz-thinking");
        wrap.appendChild(el("span", "nz-thinking-dot"));
        const label = el("span", "nz-thinking-label", THINKING_STAGES[0]);
        wrap.appendChild(label);
        bubble.appendChild(wrap);
        let i = 0;
        const timer = setInterval(() => {
            i = (i + 1) % THINKING_STAGES.length;
            label.style.opacity = 0;
            setTimeout(() => { label.textContent = THINKING_STAGES[i]; label.style.opacity = 1; }, 200);
        }, 2600);
        return () => clearInterval(timer);
    }

    function setBusy(on) {
        busy = !!on;
        sendBtn.disabled = busy;
        newBtn.disabled = busy;
        plusBtn.disabled = busy;
        if (busy) closeMenu();
        input.disabled = busy;
        if (busy && !stopThinking) {
            stopThinking = startThinking();
        } else if (!busy) {
            if (stopThinking) { stopThinking(); stopThinking = null; }
            const p = list.querySelector(".nz-pending");
            if (p) p.remove();
            input.focus();
        }
    }

    function showResult(result) {
        setBusy(false);
        if (result && result.turnId) lastTurnId = result.turnId;
        const b = addBubble("nz-agent", renderMarkdown((result && result.reply) || "No reply received."));
        if (result && result.html) {
            b.insertAdjacentHTML("beforeend", sanitize(result.html));
            const exp = el("button", "nz-export nz-print-export", "Export PDF");
            exp.type = "button";
            b.appendChild(exp);
        }
        if (result && result.document && result.document.doctype && result.document.id) {
            const open = el("button", "nz-export", "Open in Odoo");
            open.type = "button";
            open.onclick = () => openRecord(result.document.doctype, result.document.id);
            b.appendChild(open);
        }
        scrollDown();
    }

    function showError(err) {
        setBusy(false);
        addBubble("nz-agent nz-error", escapeHtml(errorText(err)));
    }

    // A long question runs in several short requests: while the server
    // answers "working", continue the same turn until the answer is final.
    function untilFinal(result) {
        if (result && result.status === "working" && result.turnId) {
            return rpc("/noviz_ai/continue", { turn_id: result.turnId }).then(untilFinal);
        }
        return result;
    }

    function send(text, showAsUser) {
        text = (text || "").trim();
        if (!text || busy) return;
        if (showAsUser !== false) addBubble("nz-user", escapeHtml(text));
        input.value = "";
        input.style.height = "";
        setBusy(true);
        rpc("/noviz_ai/send", { prompt: text, previous_turn_id: lastTurnId, can_continue: true }).then(untilFinal).then(showResult, showError);
    }

    // A "Show more" button carries the exact next call ({tool, args}), so it
    // goes straight to the relay's next page without asking the AI again.
    function nextPage(btn) {
        if (busy) return;
        let query;
        try { query = JSON.parse(btn.getAttribute("data-query")); } catch { return send(btn.getAttribute("data-action"), true); }
        // A button of a form (the relay's forms): its values go with the click.
        const form = btn.closest("form.nz-form");
        const args = form ? { ...(query.args || {}), values: formValues(form) } : query.args;
        setBusy(true);
        rpc("/noviz_ai/next_page", { tool: query.tool, args, can_continue: true }).then(untilFinal).then(showResult, showError);
    }

    // A form's values: each named input; a line table's cells are named
    // "<table>.<row>.<column>" and become that table's rows.
    function formValues(form) {
        const values = {};
        form.querySelectorAll("[name]").forEach((el) => {
            if (el.disabled) return;
            const value = el.type === "checkbox" ? (el.checked ? 1 : 0) : el.value;
            const parts = el.name.split(".");
            if (parts.length === 3) {
                const rows = (values[parts[0]] = values[parts[0]] || []);
                const row = (rows[Number(parts[1])] = rows[Number(parts[1])] || {});
                row[parts[2]] = value;
            } else {
                values[el.name] = value;
            }
        });
        Object.keys(values).forEach((k) => {
            if (Array.isArray(values[k])) values[k] = values[k].filter(Boolean);
        });
        return values;
    }

    // Export PDF prints just this answer (the browser's own save as PDF).
    function printOnly(msg) {
        msg.classList.add("nz-print-this");
        const cleanup = () => {
            msg.classList.remove("nz-print-this");
            window.removeEventListener("afterprint", cleanup);
        };
        window.addEventListener("afterprint", cleanup);
        window.print();
    }

    function onListClick(e) {
        const t = e.target;
        const nextBtn = t.closest(".erp-agent-next-page[data-query]");
        if (nextBtn) { e.preventDefault(); return nextPage(nextBtn); }
        const actionBtn = t.closest("button[data-action]");
        if (actionBtn) { e.preventDefault(); return send(actionBtn.getAttribute("data-action"), actionBtn.getAttribute("data-hidden") !== "1"); }
        const printBtn = t.closest(".nz-print-export");
        if (printBtn) { e.preventDefault(); return printOnly(printBtn.closest(".nz-msg")); }
    }

    const root = el("div", "nz-root");
    const header = el("div", "nz-header");
    header.insertAdjacentHTML("beforeend", LOGO_SVG);
    const headerText = el("div", "nz-header-text");
    headerText.appendChild(el("div", "nz-title", "Noviz AI"));
    headerText.appendChild(el("div", "nz-subtitle", "AI agent for your Odoo data"));
    header.appendChild(headerText);
    newBtn = el("button", "nz-new", "New conversation");
    newBtn.type = "button";
    newBtn.onclick = () => {
        if (busy) return;
        list.innerHTML = "";
        lastTurnId = null;
        welcome();
    };
    header.appendChild(newBtn);
    // Support: a ticket for Noviz support (support_view.js), in place of the chat.
    const supportBtn = el("button", "nz-new", "Support");
    supportBtn.type = "button";
    header.appendChild(supportBtn);
    const support = createSupportView({
        list: () => rpc("/noviz_ai/support/tickets", {}),
        raise: (subject, description) => rpc("/noviz_ai/support/raise", { subject, description }),
        get: (id) => rpc("/noviz_ai/support/ticket", { ticket_id: id }),
        addPicture: (id, file) => {
            const form = new FormData();
            form.append("ticket_id", id);
            form.append("picture", file);
            form.append("csrf_token", odoo.csrf_token);
            return fetch("/noviz_ai/support/picture/add", { method: "POST", body: form, credentials: "same-origin" }).then((r) =>
                r.json().catch(() => ({})).then((body) => {
                    if (!r.ok || body.error) throw new Error(body.error || "A picture could not be added.");
                    return body.attachment;
                })
            );
        },
        pictureUrl: (id, attachmentId) =>
            "/noviz_ai/support/picture?ticket_id=" + encodeURIComponent(id) + "&attachment_id=" + encodeURIComponent(attachmentId),
    });
    supportBtn.onclick = () => {
        const toSupport = support.element.hidden;
        support.element.hidden = !toSupport;
        list.hidden = toSupport;
        composer.hidden = toSupport;
        newBtn.hidden = toSupport;
        supportBtn.textContent = toSupport ? "Chat" : "Support";
        if (toSupport) support.open();
    };

    list = el("div", "nz-list");
    list.addEventListener("click", onListClick);

    // The composer: one rounded bar with +, the text box and a round send
    // button (ChatGPT style, the same in every Noviz AI app). The + menu holds
    // the relay's items (Approvals, Mail, ...); an item Odoo cannot answer
    // shows its empty answer ("No emails.").
    const composer = el("div", "nz-composer");
    input = el("textarea", "nz-input");
    input.rows = 1;
    input.placeholder = "Ask about your Odoo data…";
    input.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(input.value); }
    });
    // One line to start; grows with the text up to the CSS max-height.
    input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = input.scrollHeight + "px"; });
    sendBtn = el("button", "nz-send", "↑");
    sendBtn.type = "button";
    sendBtn.title = "Send";
    sendBtn.setAttribute("aria-label", "Send");
    sendBtn.onclick = () => send(input.value);
    menu = el("div", "nz-menu");
    menu.hidden = true;
    menu.setAttribute("role", "menu");
    plusBtn = el("button", "nz-plus", "+");
    plusBtn.type = "button";
    plusBtn.title = "More";
    plusBtn.setAttribute("aria-label", "More");
    plusBtn.setAttribute("aria-haspopup", "menu");
    plusBtn.setAttribute("aria-expanded", "false");
    plusBtn.hidden = true;
    plusBtn.onclick = () => (menu.hidden ? openMenu() : closeMenu());
    function openMenu() { if (busy) return; menu.hidden = false; plusBtn.setAttribute("aria-expanded", "true"); }
    function closeMenu() { if (!menu) return; menu.hidden = true; plusBtn.setAttribute("aria-expanded", "false"); }
    document.addEventListener("click", (e) => { if (!menu.hidden && !composer.contains(e.target)) closeMenu(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); });
    rpc("/noviz_ai/chat_menu", {}).then((items) => {
        (items || []).forEach((it) => {
            const item = el("button", "nz-menu-item");
            item.type = "button";
            item.setAttribute("role", "menuitem");
            item.appendChild(el("span", "nz-menu-icon", MENU_ICONS[it.id] || "•"));
            item.appendChild(el("span", "", it.label));
            item.onclick = () => {
                closeMenu();
                if (busy) return;
                if (it.prompt) return send(it.prompt);
                addBubble("nz-user", escapeHtml(it.label));
                addBubble("nz-agent", renderMarkdown(it.empty || ""));
            };
            menu.appendChild(item);
        });
    }, () => {});
    // "Attach a file": a PDF or picture, with what is typed in the box as its
    // note (for example "attach this to S00026"). The AI reads the note and
    // asks before anything is attached (the module keeps the file until then).
    const fileInput = el("input", "");
    fileInput.type = "file";
    fileInput.accept = "application/pdf,image/jpeg,image/png,image/webp";
    fileInput.hidden = true;
    fileInput.onchange = () => {
        const file = fileInput.files && fileInput.files[0];
        fileInput.value = "";
        if (!file || busy) return;
        const note = (input.value || "").trim();
        addBubble("nz-user", escapeHtml(`📎 ${file.name}${note ? ` — ${note}` : ""}`));
        input.value = "";
        input.style.height = "";
        setBusy(true);
        const form = new FormData();
        form.append("file", file, file.name);
        form.append("note", note);
        form.append("previous_turn_id", lastTurnId || "");
        form.append("csrf_token", odoo.csrf_token);
        fetch("/noviz_ai/scan", { method: "POST", body: form, credentials: "same-origin" })
            .then((r) => r.json())
            .then((answer) => {
                if (answer && answer.error) throw new Error(answer.error);
                return untilFinal(answer);
            })
            .then(showResult, showError);
    };
    const attachItem = el("button", "nz-menu-item");
    attachItem.type = "button";
    attachItem.setAttribute("role", "menuitem");
    attachItem.appendChild(el("span", "nz-menu-icon", "📎"));
    attachItem.appendChild(el("span", "", "Attach a file"));
    attachItem.onclick = () => { closeMenu(); if (!busy) fileInput.click(); };
    menu.appendChild(attachItem);
    plusBtn.hidden = false;
    composer.appendChild(fileInput);
    composer.appendChild(menu);
    composer.appendChild(plusBtn);
    composer.appendChild(input);
    composer.appendChild(sendBtn);

    root.appendChild(header);
    root.appendChild(support.element);
    root.appendChild(list);
    root.appendChild(composer);
    container.appendChild(root);

    function welcome() {
        rpc("/noviz_ai/status", {}).then((status) => {
            if (status.configured) {
                addBubble("nz-agent", renderMarkdown(
                    "Hello " + status.user_name + ". I can find, analyse, create and update records in Odoo " +
                    "within your own access rights. What would you like to do?"
                ));
            } else if (status.is_admin) {
                addBubble("nz-agent", renderMarkdown(
                    "Noviz AI is installed but has no key yet. Get a key at **noviz.in** and enter it under " +
                    "**Settings > Noviz AI**."
                ));
            } else {
                addBubble("nz-agent", renderMarkdown("Noviz AI has not been set up yet. Please ask your administrator to add the Noviz AI key."));
            }
        }, showError);
    }

    welcome();
    input.focus();
    return () => { if (stopThinking) stopThinking(); };
}

export class NovizAIChat extends Component {
    static template = "noviz_ai.Chat";
    props = useProps({ ...standardActionServiceProps });
    root = signal.ref();

    setup() {
        this.action = useService("action");
        let dispose = null;
        onMounted(() => {
            dispose = createChat(this.root(), (doctype, id) => this.openRecord(doctype, id));
        });
        onWillUnmount(() => dispose && dispose());
    }

    async openRecord(doctype, id) {
        const model = doctype.split("#")[0];
        const resId = await rpc("/noviz_ai/resolve", { model, reference: id });
        if (resId) {
            this.action.doAction({ type: "ir.actions.act_window", res_model: model, res_id: resId, views: [[false, "form"]] });
        }
    }
}

registry.category("actions").add("noviz_ai.chat", NovizAIChat);
