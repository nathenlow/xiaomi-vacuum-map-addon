# Xiaomi Vacuum Map (Home Assistant add-on)

A live map of a Xiaomi-cloud vacuum in the Home Assistant sidebar.

- Opens instantly on the last saved map, then fetches the current one from the Xiaomi cloud in the background.
- Click several rooms to get the `xiaomi_miot.call_action` to run, with the map ID read from the live map.
- Highlights the room being cleaned and the other rooms in the current run.
- Signs in to Xiaomi from the page (CAPTCHA and email/SMS code included), keeps only a session token and renews it itself.

Developed against a Roidmi Eve (`roidmi.vacuum.v60`). The map parsers also cover Dreame, Viomi and Roborock-style models, but only the Roidmi has been tried.

## Install (Home Assistant OS / Supervised)

[![Add repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fnathenlow%2Fxiaomi-vacuum-map-addon)

Or manually: Settings → Add-ons → Add-on Store → ⋮ → Repositories → add
`https://github.com/nathenlow/xiaomi-vacuum-map-addon`, then install **Xiaomi Vacuum Map**, set `entity` and `country`
on the Configuration tab, start it and enable **Show in sidebar**.

See [xiaomi_map_view/DOCS.md](xiaomi_map_view/DOCS.md) for options and security notes.

## Credits

The map parsing and Xiaomi cloud client come from
[Xiaomi Cloud Map Extractor](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor)
by Piotr Machowski (MIT, see `LICENSE`).
