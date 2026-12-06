ARG BUILD_FROM
FROM ${BUILD_FROM}

# Python and the libraries the map parser needs, from Alpine packages (no pip, no compiling).
RUN apk add --no-cache python3 py3-pillow py3-requests py3-pycryptodome

COPY app /app
COPY run.sh /run.sh
RUN chmod a+x /run.sh

CMD ["/run.sh"]
