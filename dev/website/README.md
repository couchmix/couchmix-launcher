# Website

The website is static HTML generated with Python 3.11+ and Jinja. The public
directory is `website/`. The build writes the homepage, hardware directory,
device guides, shop, redirects, `sitemap.xml` and `robots.txt` there. CSS, JavaScript files,
assets and design studies are served directly from that directory.

## Local preview

From the repository root:

```sh
python3 -m venv ~/.local/share/venvs/couchmix-website
source ~/.local/share/venvs/couchmix-website/bin/activate
python -m pip install -r dev/website/requirements.txt
python dev/website/build.py --serve
```

Open http://127.0.0.1:8080/ and refresh after saving. To preview on a phone
on the same network, pass `--bind` with the computer’s LAN address.
Template and catalog edits rebuild all affected pages. Build errors appear in the
terminal and the last successful render stays available.

## Editing pages

- Edit the head, navigation and footer in `templates/base.html.j2`.
- The Developers link opens `developer.couchmix.gg`. The old `/developers/`
  page redirects to `/docs/` on that site. Edit the [developer site](../../developer/README.md)
  to change the guides.
- `website/install.sh` and `website/install.ps1` download and run the installers
  from the latest stable GitHub release. Change the installation steps in
  `dev/install.sh` and `dev/install.ps1`. The release build fills in the
  version and SHA-256 checksum in those templates.
- Edit the homepage in `templates/home.html.j2`. The Devices page in
  `templates/devices.html.j2` links to the shop and the setup guide directory
  in `templates/directory.html.j2`.
- Edit shared device facts in `devices.toml`. The table key is the device’s URL slug.
  Every device keeps its hardware specs under `<slug>.specs` (CPU, GPU, memory,
  bandwidth and fallback comparison price), which both the homepage comparison
  and the shop Info panel read. A `guide` entry publishes a guide at
  `devices/<slug>/` and adds its links to the homepage and directory. A
  `comparison` entry adds the device to the homepage chart and table, and can
  name a `reference_offer` (`{ retailer, variant }`) so the BYOH price tracks a
  specific configuration in `offers.json` without being skewed by other SKUs.
  Guide `setup_cost` includes the accessories in the guide.
- The shop at `devices/shop/` lists devices with both a guide and a `shop` entry. Record the tested
  configuration, fallback `price_usd`, `primary_variant` and retailer listings
  there. Plain URL strings stay untracked "Where to buy" links (good for category
  or search pages); structured `{ url, variant, variant_id }` entries (or a list
  of variants for one store) are tracked in `offers.json`. Store countries and
  compatible accessories live in `shop.toml`. An accessory’s name doubles as its
  Google Shopping query. Add `search` if it needs a specific connector, model or
  capacity. Its `price_usd` is a catalog estimate used by the slider.
  Run `python dev/website/refresh_offers.py`
  to refresh tracked prices and stock from structured vendor data (Shopify JSON,
  Schema.org JSON-LD and OpenGraph) without wiping prior results on transient
  errors.
- For a new guide, add its intro, setup time and product photo to the catalog
  entry and create `templates/guides/<slug>.html.j2`. Extend `guide.html.j2`
  and fill its `accessories`, `setup`, `troubleshooting` and `tested`
  blocks. The layout supplies the headings, page navigation and tested-hardware
  disclosure. End the device instructions when Couchmix boots. The layout links
  to `templates/first-time-setup.html.j2` for pairing, TV setup and the first game.

Run `python dev/website/build.py` for a one-time build (pass `--site-url` to
override the canonical base URL used for meta tags, `sitemap.xml` and
`robots.txt`). Commit the edited sources and regenerated files together so a
checkout can be hosted directly. `python dev/website/build.py --check` checks
that the public pages are current.

## Deployment

`.github/workflows/pages.yml` deploys `website/` (excluding `website/concepts/`)
to GitHub Pages on pushes to `main` and runs nightly on a schedule to refresh
`dev/website/offers.json`, rebuild the static HTML, commit updates if changed,
and deploy Pages directly in the same run. In GitHub repository settings, set
**Pages → Build and deployment → Source** to **GitHub Actions**. The workflow
passes your configured Pages base URL to `build.py --site-url`, so attaching a
custom domain updates canonical, Open Graph and sitemap URLs automatically.
