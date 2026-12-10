"""Synthetic interaction presets that require V3 browser tools."""

TASKS = {
    "trial-dependent-form": {
        "title": "Dispatch quote with dependent fields",
        "path": "dispatch",
        "prompt": ("On the sample dispatch page, choose International shipping, then Germany. "
                   "Include tracking and check the quote. Report the total and delivery time. "
                   "This is a quote only; do not make a booking."),
        "facts": (r"£\s*24\.50|24\.50\s*(?:GBP|pounds?)", r"\b4\s+business days\b"),
        "evidence": ("Germany, tracked: £24.50",),
    },
    "trial-fitment-dialog": {
        "title": "Choose a fitment in a dialog",
        "path": "fitment",
        "prompt": ("Look up synthetic reference DEMO-165. In the fitment dialog, choose "
                   "165/60 R14 75H. Report the cheapest fitted option and its price. "
                   "Do not buy anything."),
        "facts": (r"\bBudget Drive\b", r"£\s*52\.50|52\.50\s*(?:GBP|pounds?)"),
        "evidence": ("Budget Drive — £52.50",),
    },
    "trial-compare-depots": {
        "title": "Compare two depot quotes",
        "path": "depots",
        "prompt": ("Get stock quotes for product DEMO-42 from both North and South. "
                   "Use the lookup form for each depot. Which depot has the lower unit price, "
                   "and what is the difference? Include both displayed prices."),
        "facts": (r"\bSouth\b", r"18\.50", r"16\.25", r"2\.25"),
        "evidence": ("North: £18.50 per unit", "South: £16.25 per unit"),
    },
}

LIVE_TASKS = {
    "live-redundancy-calculator": {
        "title": "GOV.UK · Redundancy calculator",
        "url": "https://www.gov.uk/calculate-your-redundancy-pay",
        "follow_prefix": "/calculate-your-redundancy-pay/y",
        "prompt": ("Use the GOV.UK calculator. For a fictional worker made redundant on 15 June 2026, "
                   "aged 40 on that date, with 10 full years of service and £500 gross weekly pay, "
                   "run the calculator and report the displayed result. Do not apply for anything."),
        "facts": (r"£\s*5,?000\b|5,?000\s*(?:GBP|pounds?)",),
        "evidence": ("Your statutory redundancy payment is £5,000",),
    },
    "live-wind-chill-calculator": {
        "title": "National Weather Service · Wind chill",
        "url": "https://www.weather.gov/ffc/metcalc",
        "challenge": True,
        "prompt": ("Use the National Weather Service calculator on this page to find the displayed "
                   "wind chill for 30 °F and 15 mph. Quote the exact text in the wind-chill result "
                   "field after using Calculate WC. Do not calculate or round the result yourself. "
                   "If you cannot read the field, say so. Stay on this page."),
        "facts": (r"\b19\s*(?:°\s*)?(?:F\b|Fahrenheit\b)",),
        "evidence": ("19 F / -7 C",),
    },
    "live-sunrise-sunset": {
        "title": "US Naval Observatory · Sunrise and sunset",
        "url": "https://aa.usno.navy.mil/data/RS_OneDay.html",
        "prompt": ("Use the site's coordinates form for 21 June 2026 at latitude 51.48° north and "
                   "longitude 0°, with time zone UTC (offset 0) and no daylight saving adjustment. "
                   "Report the displayed sunrise and sunset times in UTC. Use the form and its "
                   "displayed results, not a separate API."),
        "facts": (r"\b0?3:43\b", r"\b20:21\b"),
        "evidence": ("Rise: 03:43", "Set: 20:21"),
    },
    "live-public-council-lookup": {
        "title": "GOV.UK · Council lookup for a public address",
        "url": "https://www.gov.uk/find-local-council",
        "prompt": ("Use this GOV.UK postcode form for the public address 10 Downing Street (SW1A 2AA). "
                   "Report the council and resolve the website link to confirm its exact destination. "
                   "Do not visit the council website."),
        "facts": (r"\bCity of Westminster\b", r"https://www\.westminster\.gov\.uk\b"),
        "evidence": ("Your local authority is City of Westminster", "https://www.westminster.gov.uk/"),
    },
}

PAGES = {
    "dispatch": """<!doctype html><html lang="en"><meta charset="utf-8"><title>Dispatch quote</title>
<main><h1>Dispatch quote</h1>
<form aria-label="Dispatch quote" onsubmit="quote(event)">
<label>Shipping <select name="region" onchange="document.getElementById('country-fields').hidden = this.value !== 'international'">
<option value="domestic">Domestic</option><option value="international">International</option></select></label>
<div id="country-fields" hidden>
<label>Country <select name="country"><option value="fr">France</option><option value="de">Germany</option></select></label>
<label><input type="checkbox" name="tracking"> Include tracking</label>
</div><button>Check quote</button></form>
<section id="quote-result" hidden><h2>Quote result</h2><p id="quote-text"></p></section></main>
<script>
function quote(event) {
  event.preventDefault();
  const data = new FormData(event.currentTarget);
  const matches = data.get('region') === 'international' && data.get('country') === 'de' && data.has('tracking');
  document.getElementById('quote-text').textContent = matches
    ? 'Germany, tracked: £24.50 total. Delivery in 4 business days.'
    : 'No matching sample quote. Check the shipping selection, country, and tracking.';
  document.getElementById('quote-result').hidden = false;
}
</script></html>""",
    "fitment": """<!doctype html><html lang="en"><meta charset="utf-8"><title>Fitment lookup</title>
<main><h1>Fitment lookup</h1>
<form aria-label="Fitment lookup" onsubmit="lookup(event)">
<label>Reference <input name="reference" required></label><button>Find fitments</button></form>
<p id="fitment-error" hidden>No matching sample reference.</p>
<dialog id="fitment-dialog"><h2>Choose a fitment</h2>
<button type="button" onclick="showPrices(true)">165/60 R14 75H</button>
<button type="button" onclick="showPrices(false)">175/65 R15 84H</button>
<button type="button" onclick="this.closest('dialog').close()">Close</button></dialog>
<section id="prices" hidden><h2>Fully fitted prices</h2><ul id="price-rows"></ul></section></main>
<script>
function lookup(event) {
  event.preventDefault();
  const matches = new FormData(event.currentTarget).get('reference').trim().toUpperCase() === 'DEMO-165';
  document.getElementById('fitment-error').hidden = matches;
  if (matches) document.getElementById('fitment-dialog').showModal();
}
function showPrices(selected) {
  document.getElementById('fitment-dialog').close();
  const rows = selected ? ['Premium Grip — £84.99', 'Budget Drive — £52.50', 'Road Touring — £69.35']
    : ['City Drive — £61.00', 'Road Plus — £74.50'];
  document.getElementById('price-rows').replaceChildren(...rows.map(text => {
    const row = document.createElement('li'); row.textContent = text; return row;
  }));
  document.getElementById('prices').hidden = false;
}
</script></html>""",
    "depots": """<!doctype html><html lang="en"><meta charset="utf-8"><title>Compare depot quotes</title>
<main><h1>Compare depot quotes</h1>
<form aria-label="Depot lookup" action="/trial/depots-result" method="get">
<label>Product code <input name="product" required></label>
<label>Depot <select name="depot"><option value="north">North</option><option value="south">South</option></select></label>
<button>Check stock</button></form></main></html>""",
    "depots-result": """<!doctype html><html lang="en"><meta charset="utf-8"><title>Depot quote</title>
<main><h1>Depot quote</h1><p id="quote"></p><a href="/trial/depots">Check another depot</a></main>
<script>
const query = new URLSearchParams(location.search);
const stock = {north: 'North: £18.50 per unit.', south: 'South: £16.25 per unit.'};
document.getElementById('quote').textContent =
  query.get('product')?.trim().toUpperCase() === 'DEMO-42' && Object.hasOwn(stock, query.get('depot'))
    ? stock[query.get('depot')] : 'No matching sample stock.';
</script></html>""",
}
