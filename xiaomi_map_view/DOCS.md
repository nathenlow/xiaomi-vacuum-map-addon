# Xiaomi Vacuum Map

A live map of your Xiaomi-cloud vacuum in the Home Assistant sidebar.

- Opens instantly on the last saved map, then fetches the current one from Xiaomi in the background.
- Click several rooms to get the `xiaomi_miot.call_action` to run; the map ID is read from the live map.
- Highlights the room being cleaned and the other rooms in the current run.

## First start

1. Open **Vacuum Map** from the sidebar.
2. Sign in with your Xiaomi account. If Xiaomi asks, type the CAPTCHA and the code it emails or texts you.
3. Pick your vacuum. You won't need to sign in again: the add-on keeps a session token and renews it itself.

## Options

| Option | Meaning |
|--------|---------|
| `entity` | Your vacuum's entity ID in Home Assistant, used in the generated actions (e.g. `vacuum.my_vacuum`). |
| `country` | Your Xiaomi cloud region, preselected on the sign-in form. |
| `host` | Vacuum IP address. Only needed for Roborock-style models. |

## Security

- Your password is used only while signing in and is never saved.
- The session token is stored in the add-on's private data folder (`/data`). **Home Assistant backups include it**, so treat backups as sensitive.
- The add-on has no open port: it is reachable only through Home Assistant (ingress), so it uses Home Assistant's login.
