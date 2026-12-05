const WS_URL = null; // e.g. "wss://your-server/santa"; null = built-in simulated server
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const S = { user: null, gender: "Male", wish: "", wishNot: "", budget: 30000, min: 20000, max: 50000, event: "Secret Santa 2026", revealed: false, tab: "santa", chats: { santa: [], recipient: [] } };
const store = { get() { try { return JSON.parse(localStorage.getItem("santa-desktop") || "null") } catch (e) { return null } }, set() { try { localStorage.setItem("santa-desktop", JSON.stringify(S)) } catch (e) { } } };
const won = n => n.toLocaleString("en-US"), num = v => parseInt(String(v).replace(/\D/g, ""), 10) || 0;
let tt; function toast(t) { const e = $("#toast"); e.textContent = t; e.classList.add("on"); clearTimeout(tt); tt = setTimeout(() => e.classList.remove("on"), 1800) }
const SB = { org: 1, profile: 1, chat: 1 };
function go(id) {
    $$(".scr").forEach(s => s.classList.toggle("on", s.id === id));
    $(".app").classList.toggle("nosb", !SB[id]);
    $$("#side button").forEach(b => { b.classList.toggle("on", b.dataset.go === id); b.hidden = !!b.dataset.only && b.dataset.only !== id });
    $$("#navIn [data-go]").forEach(b => b.classList.toggle("act", b.dataset.go === id));
    if (id === "chat") { connect(); drawChat() }
    scrollTo(0, 0);
}
$$("[data-go]").forEach(b => b.onclick = () => S.user && go(b.dataset.go));
$$("[data-toast]").forEach(b => b.onclick = () => toast("Coming soon ✨"));

/* auth */
let mode = "login";
function setMode(m) {
    mode = m; const r = m === "register";
    $("#nameW").hidden = !r; $("#orgW").hidden = !r;
    $("#aT").textContent = r ? "Create Your Account" : "Welcome Back!";
    $("#aS").textContent = r ? "Let’s get started!" : "Log in to continue the holiday magic ✨";
    $("#aGo").textContent = r ? "Register" : "Log In";
    $("#aAlt").innerHTML = r ? 'Already have an account? <button class="lnk" id="aSw">Log In</button>' : 'Don’t have an account? <button class="lnk" id="aSw">Register</button>';
    $("#aSw").onclick = () => setMode(r ? "login" : "register"); $("#aM").textContent = "";
}
$$("#navOut [data-m]").forEach(b => b.onclick = () => setMode(b.dataset.m));
$("#aSw").onclick = () => setMode("register");
$("#eye").onclick = () => { const p = $("#pw"); p.type = p.type === "password" ? "text" : "password" };
$("#aGo").onclick = () => {
    const em = $("#em").value.trim(), pw = $("#pw").value, fn = $("#fn").value.trim(), e = $("#aM");
    if (mode === "register" && !fn) return e.textContent = "Please enter your full name.";
    if (!/^\S+@\S+\.\S+$/.test(em)) return e.textContent = "Enter a valid email address.";
    if (pw.length < 6) return e.textContent = "Password must be at least 6 characters.";
    S.user = { name: fn || em.split("@")[0], email: em, organizer: mode === "register" ? $("#isOrg").checked : true };
    store.set(); enter(); go("profile");
};
function enter() { $("#navOut").hidden = true; $("#navIn").hidden = false; $('#navIn [data-go="org"]').hidden = !S.user.organizer; $('#side [data-go="org"]').hidden = !S.user.organizer }

/* organizer */
function drawBud() { $("#bud").textContent = won(S.budget) }
$("#minus").onclick = () => { S.budget = Math.max(S.min, S.budget - 5000); drawBud() };
$("#plus").onclick = () => { S.budget = Math.min(S.max, S.budget + 5000); drawBud() };
$("#saveOrg").onclick = () => {
    const mn = num($("#min").value), mx = num($("#max").value), m = $("#oM");
    if (mn > mx) return m.textContent = "Min budget can’t be higher than max budget.";
    S.min = mn; S.max = mx; S.budget = Math.min(mx, Math.max(mn, S.budget)); S.event = $("#evn").value.trim() || S.event;
    drawBud(); store.set(); send({ type: "budget", budget: S.budget, min: mn, max: mx, event: S.event });
    m.textContent = ""; toast("Saved! Budget is ₩ " + won(S.budget));
};

/* profile */
$$("#gender button").forEach(b => b.onclick = () => { S.gender = b.dataset.v; $$("#gender button").forEach(x => x.classList.toggle("on", x === b)) });
["w1", "w2"].forEach(i => { const t = $("#" + i); t.oninput = () => t.parentElement.querySelector(".cnt span").textContent = t.value.length });
$("#saveP").onclick = () => {
    S.wish = $("#w1").value.trim(); S.wishNot = $("#w2").value.trim();
    if (!S.wish) return $("#pM").textContent = "Add at least one thing you’d love.";
    $("#pM").textContent = ""; store.set(); send({ type: "profile", gender: S.gender, wish: S.wish, wishNot: S.wishNot });
    toast("Profile saved ✨"); go("reveal");
};

/* reveal */
$("#open").onclick = () => {
    $("#rT").textContent = "You’re Secret Santa!"; $("#rS").textContent = "Your recipient is…";
    $("#rB").innerHTML = '<div class="pl">User123 ♡</div><p class="sub" style="color:var(--ink);margin:12px 0 16px">Make their holiday special! ✨ Budget: ₩ ' + won(S.budget) + '</p><button class="btn" id="got">Got it!</button>';
    $("#got").onclick = () => { S.revealed = true; store.set(); go("chat") };
};

/* WebSocket layer (JSON in / JSON out) */
const QUICK = {
    santa: ["I don’t know what gift to buy", "Any gift ideas?", "Budget tips?"],
    recipient: ["What’s your favorite color?", "Do you like cute or practical gifts?", "Any hints?"]
};
const REPLY = {
    "I don’t know what gift to buy": "No worries! Tell me what they love and we’ll narrow it down. 🎄",
    "Any gift ideas?": "Start with their wish list — books, skincare and cozy things are always safe. 🎁",
    "Budget tips?": () => "Stay within ₩ " + won(S.budget) + " and pick something thoughtful over expensive. 💝",
    "What’s your favorite color?": "Anything red or cozy-looking! ❤️",
    "Do you like cute or practical gifts?": "A bit of both — cute but useful! 😄",
    "Any hints?": "I love sweet treats and anything handmade. 🍪"
};
class MockSocket {
    constructor() { this.readyState = 0; setTimeout(() => { this.readyState = 1; this.onopen && this.onopen() }, 400) }
    send(raw) {
        const m = JSON.parse(raw); if (m.type !== "chat") return;
        let r = REPLY[m.text]; if (typeof r === "function") r = r();
        r = r || (m.channel === "santa" ? "Ho ho ho! Tell me more. 🎅" : "Haha, nice! Tell me more. 😊");
        setTimeout(() => this.onmessage && this.onmessage({ data: JSON.stringify({ type: "chat", channel: m.channel, text: r, ts: Date.now() }) }), 900);
    }
}
let ws = null;
function connect() {
    if (ws && ws.readyState < 2) return;
    const st = (ok, t) => $("#conn").textContent = (ok ? "● " : "○ ") + t;
    st(false, "Connecting…");
    try { ws = WS_URL ? new WebSocket(WS_URL) : new MockSocket() } catch (e) { ws = new MockSocket() }
    ws.onopen = () => { st(true, WS_URL ? "Connected" : "Demo server"); while (queue.length) ws.send(JSON.stringify(queue.shift())) };
    ws.onmessage = ev => {
        let m; try { m = JSON.parse(ev.data) } catch (e) { return }
        if (m.type === "chat") { S.chats[m.channel].push({ me: false, text: m.text, ts: m.ts }); store.set(); if ($("#chat").classList.contains("on")) drawChat() }
    };
    ws.onclose = ws.onerror = () => st(false, "Disconnected");
}
const queue = [];
function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); else { queue.push(o); if (!ws) connect() } }

/* chat */
$$("#tabs [data-c]").forEach(b => b.onclick = () => { S.tab = b.dataset.c; drawChat() });
function drawChat() {
    $$("#tabs [data-c]").forEach(b => b.classList.toggle("on", b.dataset.c === S.tab));
    const log = $("#log"); log.innerHTML = "";
    S.chats[S.tab].forEach((m, i) => {
        const r = document.createElement("div"); r.className = "r" + (m.me ? " me" : "");
        if (!m.me) { const a = document.createElement("i"); a.className = "av " + (S.tab === "santa" ? "s" : "g") + (i === 0 ? " big" : ""); r.appendChild(a) }
        const b = document.createElement("div"); b.className = "bub"; b.textContent = m.text;
        const t = document.createElement("small"); t.textContent = new Date(m.ts).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
        b.appendChild(t); r.appendChild(b); log.appendChild(r);
    });
    log.scrollTop = log.scrollHeight;
    const c = $("#chips"); c.innerHTML = "";
    QUICK[S.tab].forEach(q => { const b = document.createElement("button"); b.type = "button"; b.textContent = q; b.onclick = () => say(q); c.appendChild(b) });
}
function say(text) {
    S.chats[S.tab].push({ me: true, text, ts: Date.now() });
    send({ type: "chat", channel: S.tab, text, ts: Date.now() }); store.set(); drawChat();
}
$("#cf").onsubmit = e => { e.preventDefault(); const v = $("#ci").value.trim(); if (!v) return; $("#ci").value = ""; say(v) };
$("#log").addEventListener("click", () => { });

/* init */
(function () {
    const sv = store.get(); if (sv && sv.user) Object.assign(S, sv);
    if (!S.chats.santa.length) S.chats.santa.push({ me: false, text: "Hello! I’m Santa! 🎅 How can I help you today?", ts: Date.now() });
    if (!S.chats.recipient.length) S.chats.recipient.push({ me: false, text: "Hi! 👋 Let’s chat and share some hints about your wishlist!", ts: Date.now() });
    drawBud(); $("#evn").value = S.event; $("#min").value = won(S.min); $("#max").value = won(S.max);
    $$("#gender button").forEach(b => b.classList.toggle("on", b.dataset.v === S.gender));
    $("#w1").value = S.wish; $("#w2").value = S.wishNot;
    $$(".cnt").forEach(c => c.querySelector("span").textContent = c.previousElementSibling.value.length);
    if (S.user) { enter(); go(S.revealed ? "chat" : "profile") } else go("auth");
})();