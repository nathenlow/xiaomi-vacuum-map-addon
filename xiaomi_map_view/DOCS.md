# Xiaomi Vacuum Map

A Mi Home-style control panel for your Xiaomi vacuums, in the Home Assistant sidebar. There is nothing to configure in the add-on options: everything is set up in the web UI.

- Any number of vacuums. Sign in once, then add the ones you want.
- Opens instantly on the last saved map, then fetches the current one from Xiaomi in the background.
- Controls: partition cleaning (multi-select rooms), whole-map cleaning, pause/resume, return to dock, collect dust, suction, mop water, double clean, Y-path mopping, find robot.
- Settings: robot, dust station and voice settings, consumables with reset. Settings are read from the model's MIoT spec, so other models show what they support.
- Control is local first (miIO/MIoT over your network, needs the vacuum's IP address); Xiaomi's cloud is used for the map and as a fallback.

## First start

1. Open **Vacuum Map** from the sidebar.
2. Sign in with your Xiaomi account. If Xiaomi asks, type the CAPTCHA and the code it sends you.
3. Choose your vacuums and enter each one's IP address (found in your router).

Not yet available: Area and Point cleaning, Regular cleaning, Cleaning record (they need command formats that are not known yet).

## Security

- Your password is used only while signing in and is never saved.
- The Xiaomi session and each vacuum's device token are stored in the add-on's private data folder (`/data`). **Home Assistant backups include them**, so treat backups as sensitive.
- The add-on has no open port: it is reachable only through Home Assistant (ingress), so it uses Home Assistant's login.
