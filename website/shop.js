const form = document.getElementById("shop-filters");
const { type, tier, model, country, items, min: minPrice, max: maxPrice } = form.elements;
const devices = document.getElementById("devices");
const accessories = document.getElementById("accessories");
const empty = document.getElementById("shop-empty");
const status = document.getElementById("shop-status");
const priceTrack = form.querySelector(".shop-price-track");
const priceValues = document.getElementById("shop-price-values");
const modelFilter = form.querySelector(".shop-model-filter");
const filterToggle = form.querySelector(".shop-filter-toggle");
const highestPrice = Math.max(1, ...Array.from(document.querySelectorAll("[data-price]"), card => Number(card.dataset.price)));
const priceLimit = Math.ceil(highestPrice / 10) * 10;
minPrice.max = maxPrice.max = priceLimit;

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

function updateModelOptions() {
  for (const option of model.options) {
    const matches = !option.value || (
      (!type.value || option.dataset.type === type.value) &&
      (!tier.value || option.dataset.tier === tier.value)
    );
    option.hidden = !matches;
    option.disabled = !matches;
  }
  if (model.selectedOptions[0]?.disabled) model.value = "";
}

function showListings() {
  const low = minPrice.valueAsNumber;
  const high = maxPrice.valueAsNumber;
  priceValues.textContent = `$${low}–$${high}`;
  minPrice.setAttribute("aria-valuetext", `${low} US dollars`);
  minPrice.setAttribute("aria-valuemax", high);
  maxPrice.setAttribute("aria-valuetext", `${high} US dollars`);
  maxPrice.setAttribute("aria-valuemin", low);
  priceTrack.style.setProperty("--low", (100 * low / priceLimit) + "%");
  priceTrack.style.setProperty("--high", (100 * high / priceLimit) + "%");
  const models = new Set([...model.options]
    .filter(option => option.value && !option.disabled && (!model.value || option.value === model.value))
    .map(option => option.value));
  const showParts = items.value === "accessories";
  modelFilter.hidden = !showParts && !model.value;
  devices.hidden = showParts;
  accessories.hidden = !showParts;
  const section = showParts ? accessories : devices;
  let count = 0;

  for (const card of section.querySelectorAll("article")) {
    const compatible = card.dataset.models.split(" ").some(slug => models.has(slug));
    let hasSeller = false;
    for (const seller of card.querySelectorAll("[data-countries]")) {
      seller.hidden = !!country.value && !seller.dataset.countries.split(" ").includes(country.value);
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

  for (const link of devices.querySelectorAll(".shop-parts-link")) {
    const url = new URL(link.href);
    for (const filter of [type, tier, country]) {
      if (filter.value) url.searchParams.set(filter.name, filter.value);
      else url.searchParams.delete(filter.name);
    }
    setPriceParams(url.searchParams);
    link.href = url.href;
  }

  const noun = showParts ? (count === 1 ? "accessory" : "accessories") : (count === 1 ? "device" : "devices");
  status.textContent = count + " " + noun + " with matching retailers.";
  empty.hidden = count > 0;
}

function restoreFilters() {
  const params = new URLSearchParams(location.search);
  // Native range inputs clamp out-of-bounds values to the catalog limits.
  minPrice.value = /^\d+$/.test(params.get("min")) ? params.get("min") : 0;
  maxPrice.value = /^\d+$/.test(params.get("max")) ? params.get("max") : priceLimit;
  if (minPrice.valueAsNumber > maxPrice.valueAsNumber) {
    [minPrice.value, maxPrice.value] = [maxPrice.value, minPrice.value];
  }
  for (const filter of [type, tier]) {
    filter.value = params.get(filter.name) || "";
    if (filter.selectedIndex < 0) filter.value = "";
  }
  model.value = params.get("device") || "";
  if (model.selectedIndex < 0) model.value = "";
  updateModelOptions();
  country.value = (params.get("country") || "").toUpperCase();
  if (country.selectedIndex < 0) country.value = "";
  items.value = params.get("items") === "accessories" ? "accessories" : "devices";
  showListings();
}

function changeFilters() {
  updateModelOptions();
  const url = new URL(location.href);
  for (const key of ["device", "type", "tier", "country", "items"]) url.searchParams.delete(key);
  if (type.value) url.searchParams.set("type", type.value);
  if (tier.value) url.searchParams.set("tier", tier.value);
  if (model.value) url.searchParams.set("device", model.value);
  if (country.value) url.searchParams.set("country", country.value);
  if (items.value === "accessories") url.searchParams.set("items", items.value);
  setPriceParams(url.searchParams);
  if (url.href !== location.href) history.pushState(null, "", url);
  showListings();
}

form.addEventListener("change", changeFilters);
filterToggle.addEventListener("click", () => {
  filterToggle.setAttribute("aria-expanded", String(filterToggle.getAttribute("aria-expanded") === "false"));
});
priceTrack.addEventListener("input", ({ target }) => {
  if (minPrice.valueAsNumber > maxPrice.valueAsNumber) {
    target.value = target === minPrice ? maxPrice.value : minPrice.value;
  }
  showListings();
});
empty.querySelector("button").addEventListener("click", () => {
  type.value = "";
  tier.value = "";
  model.value = "";
  country.value = "";
  minPrice.value = 0;
  maxPrice.value = priceLimit;
  changeFilters();
  (type.getClientRects().length ? type : filterToggle).focus();
});
window.addEventListener("popstate", restoreFilters);
window.addEventListener("pageshow", restoreFilters);
restoreFilters();
form.hidden = false;
