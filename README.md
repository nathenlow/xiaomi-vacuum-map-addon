# Xiaomi Vacuum Map (Home Assistant add-on)

A Mi Home-style control panel for your Xiaomi vacuums in the Home Assistant sidebar.

- Sign in to Xiaomi from the page and add any number of vacuums. No add-on options to fill in.
- Partition (multi-room), whole-map cleaning, pause/resume, dock, collect dust, suction, mop water, double clean, Y-path mopping, consumables and more.
- Local first: commands go to the vacuum over your network (miIO/MIoT); the Xiaomi cloud is used for the map and as a fallback.
- Opens instantly on the last saved map, then fetches the current one in the background.

Developed against a Roidmi Eve (`roidmi.vacuum.v60`); other models get the controls their MIoT spec exposes.

## Install (Home Assistant OS / Supervised)

[![Add repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fnathenlow%2Fxiaomi-vacuum-map-addon)

Or manually: Settings → Add-ons → Add-on Store → ⋮ → Repositories → add
`https://github.com/nathenlow/xiaomi-vacuum-map-addon`, then install **Xiaomi Vacuum Map**, start it and enable **Show in sidebar**.

See [xiaomi_map_view/DOCS.md](xiaomi_map_view/DOCS.md) for options and security notes.

## Dashboard card

To put the same panel on a dashboard, add the card as a resource (Settings → Dashboards → ⋮ → Resources → JavaScript module):

```
https://cdn.jsdelivr.net/gh/nathenlow/xiaomi-vacuum-map-addon@main/www/xiaomi-vacuum-card.js
```

or copy [www/xiaomi-vacuum-card.js](www/xiaomi-vacuum-card.js) to `/config/www/` and use `/local/xiaomi-vacuum-card.js`. Then add a card:

```yaml
type: custom:xiaomi-vacuum-card
device: "441961054"   # optional: your vacuum's did, opens it directly
height: 780           # optional, pixels
```

The card finds the add-on itself and opens it through Home Assistant's ingress, so it needs an administrator account
and the add-on running.

## Credits

The map parsing and Xiaomi cloud client come from
[Xiaomi Cloud Map Extractor](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor)
by Piotr Machowski (MIT, see `LICENSE`).
