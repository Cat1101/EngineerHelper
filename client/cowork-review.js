const id = new URLSearchParams(location.search).get("id");
const login = document.querySelector("#login");
const endpoint = "/api/work/catalog/" + encodeURIComponent(id);
const button = document.querySelector("#confirm");
const status = document.querySelector("#status");
const fieldLabels = {availability: "Доступность", characteristic: "Характеристика"};
const availabilityLabels = {unknown: "Не указана", available: "Доступен", repair: "В ремонте"};
async function request(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) login.hidden = false;
    throw new Error(data.error);
  }
  return data;
}
try {
  if (!id || !/^[a-f0-9]{32}$/.test(id)) throw new Error("Откройте ссылку из предложения GigaCowork.");
  login.href = "/auth/login?review=" + id;
  const session = await request("/api/session");
  const change = await request(endpoint);
  const labelValue = value => change.field === "availability" ? availabilityLabels[value] : value;
  for (const [label, value] of Object.entries({
    "Станок": change.model, "Участок": change.shop, "Инвентарный номер": change.inventory_number,
    "Запись": change.record.document + ", стр. " + change.record.page, "Поле": fieldLabels[change.field],
    "Было": labelValue(change.before), "Станет": labelValue(change.after), "Основание": change.basis,
    "Источник": change.source, "Предложил": change.author.display_name,
  })) {
    const term = document.createElement("dt"), detail = document.createElement("dd");
    term.textContent = label;
    detail.textContent = value ?? "Не указано";
    document.querySelector("#fields").append(term, detail);
  }
  button.hidden = Boolean(change.confirmed_at);
  if (change.confirmed_at) status.textContent = "Подтверждено " + change.confirmed_at;
  button.onclick = async () => {
    button.disabled = true;
    try {
      await request(endpoint, {method: "POST", headers: {"X-CSRF-Token": session.csrf_token}});
      button.hidden = true;
      status.textContent = "Изменение подтверждено";
    } catch (error) {status.textContent = error.message; button.disabled = false;}
  };
} catch (error) {status.textContent = error.message;}
