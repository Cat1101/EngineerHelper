export let session;
export let senior = false;
let leaving = false;
const channel = typeof BroadcastChannel === "function" ? new BroadcastChannel("engineer-helper-auth") : null;

function leave(destination = "/") {
  if (leaving) return;
  leaving = true;
  session = null;
  document.body.replaceChildren();
  location.replace(destination);
}

export async function api(url, options = {}) {
  const owner = session;
  const target = new URL(url, location.href);
  if (!owner || target.origin !== location.origin || !target.pathname.startsWith("/api/")) {
    throw new Error("Запрос вне рабочей сессии.");
  }
  const headers = new Headers(options.headers);
  headers.set("X-CSRF-Token", owner.csrf_token);
  const response = await fetch(target, { ...options, headers, mode: "same-origin", redirect: "error", cache: "no-store" });
  if (owner !== session) throw new Error("Сессия изменена.");
  if (response.status === 401) leave();
  if ([403, 503].includes(response.status)) {
    const data = await response.clone().json().catch(() => ({}));
    if (["csrf", "provider"].includes(data.code)) leave();
  }
  return response;
}

async function logout() {
  const control = document.getElementById("logout");
  control.disabled = true;
  try {
    const response = await api("/api/logout", { method: "POST" });
    if (!response.ok) throw new Error();
    const result = await response.json();
    channel?.postMessage("logout");
    leave(result.logout_url);
  } catch {
    control.disabled = false;
    control.textContent = "Повторить выход";
  }
}

async function verify() {
  try {
    const response = await api("/api/session");
    const account = await response.json();
    if (!response.ok || account.csrf_token !== session?.csrf_token) leave();
  } catch {
    leave();
  }
}

export async function start() {
  const message = document.getElementById("login-message");
  const link = document.getElementById("login");
  try {
    const response = await fetch("/api/session", { cache: "no-store", redirect: "error" });
    if (response.status === 401) {
      message.textContent = "Войдите, чтобы открыть чертёж и свои работы.";
      link.hidden = false;
      return;
    }
    const account = await response.json();
    if (!response.ok) throw new Error(account.error || "Вход временно недоступен.");
    session = account;
    senior = session.roles.includes("senior_engineer");
    const role = senior ? "Старший технолог" : session.roles.includes("engineer") ? "Технолог" : "";
    document.getElementById("account").textContent = [session.display_name, role].filter(Boolean).join(" · ");
    document.getElementById("logout").onclick = logout;
    document.getElementById("logout").hidden = false;
    setTimeout(() => leave(), session.expires_in * 1000);
    channel?.addEventListener("message", () => leave());
    window.addEventListener("pageshow", event => { if (event.persisted) leave(); });
    window.addEventListener("focus", verify);
    setInterval(verify, 60000);
    if (!role) {
      message.textContent = "Нет доступа к работам. Попросите администратора назначить роль в Keycloak.";
      return;
    }
    await import("./app.js");
    document.getElementById("sign-in").hidden = true;
    document.querySelector("main").hidden = false;
  } catch (error) {
    message.textContent = error instanceof TypeError ? "Сервер недоступен. Проверьте подключение." : error.message;
    link.href = "/";
    link.textContent = "Повторить";
    link.hidden = false;
  }
}
