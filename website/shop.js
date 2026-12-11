const form = document.getElementById("shop-filters");
const { type, tier, model, country, items, stock, min: minPrice, max: maxPrice } = form.elements;
const devices = document.getElementById("devices");
const accessories = document.getElementById("accessories");
const empty = document.getElementById("shop-empty");
const status = document.getElementById("shop-status");
const priceFilter = form.querySelector(".shop-price");
const priceLabel = document.getElementById("shop-price-label");
const priceReset = document.getElementById("shop-price-reset");
const priceTrack = form.querySelector(".shop-price-track");
const priceValues = document.getElementById("shop-price-values");
const modelFilter = form.querySelector(".shop-model-filter");
const filterToggle = form.querySelector(".shop-filter-toggle");
const menus = form.querySelectorAll(".shop-menu");
const modelOptions = new Map(Array.from(model, option => [option.value, option]));
const accessoryLinks = document.querySelectorAll(".shop-parts-link");
const highestPrice = Math.max(1, ...Array.from(document.querySelectorAll("[data-price]"), card => Number(card.dataset.price)));
const priceLimit = Math.ceil(highestPrice / 10) * 10;
minPrice.max = maxPrice.max = priceLimit;

let displayedCountry;
let formatPrice;

function updatePriceCurrency() {
  if (displayedCountry === country.value) return;
  displayedCountry = country.value;
  const { currency, rate } = form.querySelector("[name=country]:checked").dataset;
  const formatter = new Intl.NumberFormat(document.documentElement.lang, {
    style: "currency", currency, minimumFractionDigits: 0, maximumFractionDigits: 0,
  });
  formatPrice = usd => formatter.format(usd * Number(rate));

  for (const price of document.querySelectorAll("[data-estimate-usd]")) {
    price.textContent = "~" + formatPrice(price.dataset.estimateUsd);
    price.title = "Estimated price in " + currency;
  }
  for (const price of devices.querySelectorAll("[data-offer-usd]")) {
    const listed = price.dataset.listedPrice;
    const convert = country.value && price.dataset.currency !== currency;
    price.textContent = convert ? "~" + formatPrice(price.dataset.offerUsd) : listed;
    price.title = `Retailer price: ${listed} ${price.dataset.currency}`;
  }
}

function setPriceParams(params) {
  if (minPrice.valueAsNumber > 0) params.set("min", minPrice.value);
  else params.delete("min");
  if (maxPrice.valueAsNumber < priceLimit) params.set("max", maxPrice.value);
  else params.delete("max");
}

function setPanel(button, expanded) {
  document.getElementById(button.getAttribute("aria-controls")).hidden = !expanded;
  button.setAttribute("aria-expanded", String(expanded));
}

for (const button of devices.querySelectorAll(".shop-actions button[aria-controls]")) {
  setPanel(button, false);
  button.hidden = false;
  button.addEventListener("click", () => {
    const open = button.parentElement.querySelector('button[aria-expanded="true"]');
    if (open) setPanel(open, false);
    if (open !== button) setPanel(button, true);
  });
}

function updateFilterMenus() {
  for (const option of model) {
    const matches = !option.value || (
      (!type.value || option.dataset.type === type.value) &&
      (!tier.value || option.dataset.tier === tier.value)
    );
    option.closest("label").hidden = !matches;
    option.disabled = !matches;
    if (!matches && option.checked) model[0].checked = true;
  }
  for (const option of form.querySelectorAll(".shop-option input:checked")) {
    const summary = option.closest("details").querySelector("summary .shop-option-label");
    summary.replaceWith(option.nextElementSibling.cloneNode(true));
  }
}

function showListings() {
  updatePriceCurrency();
  const low = minPrice.valueAsNumber;
  const high = maxPrice.valueAsNumber;
  const lowLabel = formatPrice(low);
  const highLabel = formatPrice(high);
  priceValues.textContent = `${lowLabel}–${highLabel}`;
  const fullRange = low === 0 && high === priceLimit;
  priceLabel.textContent = fullRange ? "Any price" : priceValues.textContent;
  priceReset.disabled = fullRange;
  minPrice.setAttribute("aria-valuetext", lowLabel);
  minPrice.setAttribute("aria-valuemax", high);
  maxPrice.setAttribute("aria-valuetext", highLabel);
  maxPrice.setAttribute("aria-valuemin", low);
  priceTrack.style.setProperty("--low", (100 * low / priceLimit) + "%");
  priceTrack.style.setProperty("--high", (100 * high / priceLimit) + "%");
  const models = new Set([...model]
    .filter(option => option.value && !option.disabled && (!model.value || option.value === model.value))
    .map(option => option.value));
  const showParts = items.value === "accessories";
  stock.closest("label").hidden = showParts;
  if (!showParts && !model.value && modelFilter.contains(document.activeElement)) {
    form.querySelector(".shop-type-filter summary").focus();
  }
  modelFilter.hidden = !showParts && !model.value;
  devices.hidden = showParts;
  accessories.hidden = !showParts;
  const section = showParts ? accessories : devices;
  let count = 0;

  for (const card of section.querySelectorAll("article")) {
    const compatible = card.dataset.models.split(" ").some(slug => models.has(slug));
    let hasSeller = showParts;
    for (const seller of card.querySelectorAll("[data-countries]")) {
      const matchesCountry = !country.value || seller.dataset.countries.split(" ").includes(country.value);
      const available = ["in_stock", "limited"].includes(seller.dataset.availability);
      seller.hidden = !matchesCountry || (stock.checked && !available);
      if (!seller.hidden) hasSeller = true;
    }
    const price = Number(card.dataset.price);
    card.hidden = !compatible || !hasSeller || price < low || price > high;
    if (!card.hidden) {
      count++;
      if (!showParts && model.value === card.dataset.models && !card.querySelector('.shop-info[aria-expanded="true"]')) {
        setPanel(card.querySelector(".shop-buy"), true);
      }
    }
  }

  if (showParts) {
    for (const link of accessories.querySelectorAll("h3 a")) {
      const url = new URL(link.href);
      if (country.value) url.searchParams.set("gl", country.value.toLowerCase());
      else url.searchParams.delete("gl");
      link.href = url.href;
    }
  }

  for (const link of accessoryLinks) {
    const url = new URL(link.href);
    const targetModel = modelOptions.get(url.searchParams.get("device"));
    for (const key of ["type", "tier", "country"]) {
      const value = form.elements[key].value;
      if (value && (key === "country" || targetModel.dataset[key] === value)) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    setPriceParams(url.searchParams);
    link.href = url.href;
  }

  const noun = showParts ? (count === 1 ? "accessory" : "accessories") : (count === 1 ? "device" : "devices");
  status.textContent = count + " matching " + noun + ".";
  empty.hidden = count > 0;
}

function restoreFilters() {
  for (const menu of menus) menu.open = false;
  const params = new URLSearchParams(location.search);
  // Native range inputs clamp out-of-bounds values to the catalog limits.
  minPrice.value = /^\d+$/.test(params.get("min")) ? params.get("min") : 0;
  maxPrice.value = /^\d+$/.test(params.get("max")) ? params.get("max") : priceLimit;
  if (minPrice.valueAsNumber > maxPrice.valueAsNumber) {
    [minPrice.value, maxPrice.value] = [maxPrice.value, minPrice.value];
  }
  for (const key of ["type", "tier", "model", "country"]) {
    let value = params.get(key === "model" ? "device" : key) || "";
    if (key === "country") value = value.toUpperCase();
    const group = form.elements[key];
    const selected = Array.from(group).find(option => option.value === value);
    (selected || group[0]).checked = true;
  }
  updateFilterMenus();
  items.value = params.get("items") === "accessories" ? "accessories" : "devices";
  stock.checked = items.value === "devices" && params.get("stock") === "1";
  showListings();
}

function changeFilters() {
  updateFilterMenus();
  const url = new URL(location.href);
  for (const key of ["device", "type", "tier", "country", "items", "stock"]) url.searchParams.delete(key);
  if (type.value) url.searchParams.set("type", type.value);
  if (tier.value) url.searchParams.set("tier", tier.value);
  if (model.value) url.searchParams.set("device", model.value);
  if (country.value) url.searchParams.set("country", country.value);
  if (items.value === "accessories") url.searchParams.set("items", items.value);
  else if (stock.checked) url.searchParams.set("stock", stock.value);
  setPriceParams(url.searchParams);
  if (url.href !== location.href) history.pushState(null, "", url);
  showListings();
}

form.addEventListener("change", changeFilters);
function closeOtherMenus(target) {
  for (const menu of menus) {
    if (!menu.contains(target)) menu.open = false;
  }
}
document.addEventListener("click", ({ target }) => closeOtherMenus(target));
document.addEventListener("keyup", ({ key, target }) => {
  if (key === "Tab") closeOtherMenus(target);
});
for (const menu of menus) {
  const summary = menu.querySelector("summary");
  const panel = menu.querySelector(".shop-panel");
  menu.addEventListener("toggle", () => {
    if (!menu.open) return;
    const bounds = form.getBoundingClientRect();
    const trigger = summary.getBoundingClientRect();
    const width = panel.offsetWidth;
    const fitsRight = trigger.left + width <= bounds.right;
    menu.classList.toggle("align-start", trigger.right - width < bounds.left || (menu !== priceFilter && fitsRight));
  });
  menu.addEventListener("keydown", event => {
    if (event.key === "Escape" && menu.open) {
      menu.open = false;
      summary.focus();
      event.preventDefault();
    } else if (menu !== priceFilter && event.key === "ArrowDown" && event.target === summary) {
      menu.open = true;
      menu.querySelector("input:checked").focus();
      event.preventDefault();
    } else if (["Enter", " "].includes(event.key) && event.target.matches('input[type="radio"]')) {
      event.target.click();
      menu.open = false;
      summary.focus();
      event.preventDefault();
    }
  });
  menu.addEventListener("click", event => {
    if (event.target.matches('input[type="radio"]') && (event.detail || event.pointerType)) {
      menu.open = false;
      summary.focus();
    }
  });
}
priceReset.addEventListener("click", () => {
  minPrice.value = 0;
  maxPrice.value = priceLimit;
  changeFilters();
  minPrice.focus();
});
filterToggle.addEventListener("click", () => {
  for (const menu of menus) menu.open = false;
  filterToggle.setAttribute("aria-expanded", String(filterToggle.getAttribute("aria-expanded") === "false"));
});
priceTrack.addEventListener("input", ({ target }) => {
  if (minPrice.valueAsNumber > maxPrice.valueAsNumber) {
    target.value = target === minPrice ? maxPrice.value : minPrice.value;
  }
  showListings();
});
empty.querySelector("button").addEventListener("click", () => {
  for (const group of [type, tier, model, country]) group[0].checked = true;
  stock.checked = false;
  minPrice.value = 0;
  maxPrice.value = priceLimit;
  changeFilters();
  const typeSummary = form.querySelector(".shop-type-filter summary");
  (typeSummary.getClientRects().length ? typeSummary : filterToggle).focus();
});
window.addEventListener("popstate", restoreFilters);
window.addEventListener("pageshow", restoreFilters);
restoreFilters();
form.hidden = false;
