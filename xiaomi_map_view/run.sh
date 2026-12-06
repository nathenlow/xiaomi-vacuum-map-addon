#!/usr/bin/with-contenv bashio
bashio::log.info "Starting Xiaomi Vacuum Map (open it from the sidebar)"
cd /app
exec python3 /app/serve_map.py --addon
