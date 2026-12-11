# Website

The website is static HTML generated with Python 3.11+ and Jinja. The public
directory is `website/`. The build writes the homepage, hardware directory,
device guides, developer page, shop, `sitemap.xml` and `robots.txt` there. CSS, JavaScript files,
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
- Edit the homepage in `templates/home.html.j2`. The Devices page in
  `templates/devices.html.j2` links to the shop and the setup guide directory
  in `templates/directory.html.j2`.
- Edit shared device facts in `devices.toml`. The table key is the device’s URL slug.
  A `guide` entry publishes a guide at `hardware/<slug>/` and adds its links to
  the homepage and directory. A `comparison` entry adds the device to the chart
  and specs table. Either entry can exist independently. Comparison price is the
  device price; guide setup cost includes the accessories in the guide.
- The shop lists devices with both a guide and a `shop` entry. Record the tested
  configuration and retailer URLs there. The Info panel reads the homepage comparison
  data. For devices outside the comparison, add available guide specs under `<slug>.specs`.
  Store countries and compatible accessories
  are listed in `shop.toml`. Each shop item’s `price_usd` is a rounded reference
  price for that item or configuration. The slider uses these estimates across all
  storefronts. Developer documentation
  links live in `templates/developers.html.j2`.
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
to GitHub Pages on pushes to `main`. In GitHub repository settings, set
**Pages → Build and deployment → Source** to **GitHub Actions**. The workflow
passes your configured Pages base URL to `build.py --site-url`, so attaching a
custom domain updates canonical, Open Graph and sitemap URLs automatically.
