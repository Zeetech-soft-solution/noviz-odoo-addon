/** @odoo-module **/
/* Support: raise a ticket for Noviz support (subject, description, up to three
 * pictures) and follow the user's tickets, their status and Noviz support's
 * solution. The same view in every Noviz AI app; only `api` differs:
 *   api.list() -> tickets, api.raise(subject, description) -> ticket,
 *   api.get(id) -> ticket with attachments, api.addPicture(id, file),
 *   api.pictureUrl(id, attachmentId) -> an address the page may show.
 * Text from a ticket is always shown as text. */
const TYPES = ["image/png", "image/jpeg", "image/webp"];
const MAX_PICTURES = 3;
const MAX_BYTES = 5 * 1024 * 1024;
const STATUS = { open: "Open", in_progress: "In progress", resolved: "Resolved" };

function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
}

function when(iso) {
    try { return new Date(iso).toLocaleString(); } catch { return iso; }
}

function message(err) {
    return (err && err.data && err.data.message) || (err && err.message) || "Something went wrong. Please try again.";
}

export function createSupportView(api) {
    const root = el("div", "nz-support");
    root.hidden = true;
    let tab = "new";
    let tickets = [];
    let pictures = [];
    let open = null;
    let done = "";

    function load() {
        return api.list().then((list) => { tickets = list || []; render(); }, (e) => { done = ""; render(message(e)); });
    }

    function render(error) {
        root.innerHTML = "";
        const tabs = el("div", "nz-support-tabs");
        tabs.setAttribute("role", "tablist");
        [["new", "New ticket"], ["mine", "My tickets" + (tickets.length ? " (" + tickets.length + ")" : "")]].forEach(([id, label]) => {
            const b = el("button", tab === id ? "active" : "", label);
            b.type = "button";
            b.setAttribute("role", "tab");
            b.setAttribute("aria-selected", String(tab === id));
            b.onclick = () => {
                tab = id;
                if (id === "new") done = "";
                render();
                if (id === "mine") load();
            };
            tabs.appendChild(b);
        });
        root.appendChild(tabs);
        if (tab === "new") renderForm(error);
        else renderTickets(error);
    }

    function renderForm(error) {
        const form = el("form", "nz-support-form");
        form.appendChild(el("p", "nz-support-note", "Tell Noviz support about a problem: what happened, copied text, screenshots."));
        const subjectLabel = el("label", "", "Subject");
        const subject = el("input");
        subject.maxLength = 200;
        subject.required = true;
        subjectLabel.appendChild(subject);
        const descLabel = el("label", "", "Description");
        const description = el("textarea");
        description.rows = 7;
        description.maxLength = 10000;
        description.required = true;
        description.placeholder = "What happened? Paste the text or a screenshot here.";
        descLabel.appendChild(description);
        const pics = el("div", "nz-support-pictures");
        const file = el("input");
        file.type = "file";
        file.multiple = true;
        file.accept = TYPES.join(",");
        pics.appendChild(file);
        const err = el("p", "nz-support-error", error || "");
        err.hidden = !error;
        const submit = el("button", "nz-support-submit", "Raise ticket");
        submit.type = "submit";
        const showError = (m) => { err.textContent = m || ""; err.hidden = !m; };
        const drawPictures = () => {
            pics.querySelectorAll(".nz-support-chip").forEach((n) => n.remove());
            pictures.forEach((f, i) => {
                const chip = el("span", "nz-support-chip", f.name);
                const x = el("button", "", "×");
                x.type = "button";
                x.setAttribute("aria-label", "Remove");
                x.onclick = () => { pictures.splice(i, 1); drawPictures(); };
                chip.appendChild(x);
                pics.appendChild(chip);
            });
        };
        const addFiles = (files) => {
            showError("");
            for (const f of Array.from(files || [])) {
                if (!TYPES.includes(f.type)) { showError("Only pictures can be attached (PNG, JPEG or WebP)."); continue; }
                if (f.size > MAX_BYTES) { showError("A picture is too large (5 MB at most)."); continue; }
                if (pictures.length >= MAX_PICTURES) { showError(MAX_PICTURES + " pictures at most."); break; }
                pictures.push(f);
            }
            drawPictures();
        };
        file.onchange = () => { addFiles(file.files); file.value = ""; };
        form.addEventListener("paste", (e) => { if (e.clipboardData && e.clipboardData.files.length) addFiles(e.clipboardData.files); });
        form.onsubmit = async (e) => {
            e.preventDefault();
            const s = subject.value.trim();
            const d = description.value.trim();
            if (!s || !d) return showError("Subject and description are required.");
            submit.disabled = true;
            submit.textContent = "Sending…";
            showError("");
            try {
                const ticket = await api.raise(s, d);
                for (const p of pictures) await api.addPicture(ticket.id, p);
                pictures = [];
                done = "Ticket #" + ticket.number + " raised. Noviz support will look into it.";
                tab = "mine";
                await load();
                await show(ticket.id);
            } catch (ex) {
                showError(message(ex));
                submit.disabled = false;
                submit.textContent = "Raise ticket";
            }
        };
        form.appendChild(subjectLabel);
        form.appendChild(descLabel);
        form.appendChild(pics);
        form.appendChild(err);
        form.appendChild(submit);
        drawPictures();
        root.appendChild(form);
    }

    function renderTickets(error) {
        if (done) root.appendChild(el("p", "nz-support-ok", done));
        if (error) root.appendChild(el("p", "nz-support-error", error));
        if (!tickets.length) {
            root.appendChild(el("p", "nz-support-note", "No tickets yet."));
            return;
        }
        const table = el("table", "nz-support-table");
        const head = el("tr");
        ["#", "Subject", "Status", "Raised"].forEach((h) => head.appendChild(el("th", "", h)));
        table.appendChild(el("thead")).appendChild(head);
        const body = el("tbody");
        tickets.forEach((t) => {
            const tr = el("tr", open && open.id === t.id ? "active" : "");
            tr.appendChild(el("td", "", String(t.number)));
            tr.appendChild(el("td", "", t.subject));
            const st = el("td");
            st.appendChild(el("span", "nz-support-status " + t.status, STATUS[t.status] || t.status));
            tr.appendChild(st);
            tr.appendChild(el("td", "", when(t.createdAt)));
            tr.onclick = () => show(t.id);
            body.appendChild(tr);
        });
        table.appendChild(body);
        root.appendChild(table);
        if (open) renderDetail(open);
    }

    function renderDetail(t) {
        const d = el("div", "nz-support-detail");
        const h = el("h4", "", "#" + t.number + " " + t.subject + " ");
        h.appendChild(el("span", "nz-support-status " + t.status, STATUS[t.status] || t.status));
        d.appendChild(h);
        d.appendChild(el("div", "nz-support-note", "Raised " + when(t.createdAt) + " · updated " + when(t.updatedAt)));
        d.appendChild(el("pre", "nz-support-text", t.description));
        if ((t.attachments || []).length) {
            const thumbs = el("div", "nz-support-thumbs");
            t.attachments.forEach((a) => {
                const link = el("a");
                link.target = "_blank";
                link.rel = "noopener noreferrer";
                const img = el("img");
                img.alt = "Picture attached to the ticket";
                link.appendChild(img);
                thumbs.appendChild(link);
                // An address, or a promise of one (an app that loads pictures through its own server code).
                Promise.resolve(api.pictureUrl(t.id, a.id)).then((src) => { link.href = src; img.src = src; }, () => link.remove());
            });
            d.appendChild(thumbs);
        }
        d.appendChild(el("h5", "", "Solution"));
        if (t.solution) d.appendChild(el("pre", "nz-support-text", t.solution));
        else d.appendChild(el("p", "nz-support-note", "Not yet. Noviz support will add it here."));
        root.appendChild(d);
    }

    function show(id) {
        return api.get(id).then((t) => { open = t; render(); }, (e) => render(message(e)));
    }

    let loaded = false;
    return {
        element: root,
        open() {
            if (!loaded) { loaded = true; load(); }
            render();
        },
    };
}
