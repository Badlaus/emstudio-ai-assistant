FROM docker.n8n.io/n8nio/n8n:2.49.7
COPY --chown=node:node preview/emstudio.html preview/emstudio-preview.js workflows/*.json /opt/emstudio-preview/
ENTRYPOINT ["tini", "--", "/bin/sh", "-ec", "public=/home/node/.cache/n8n/public/static; mkdir -p \"$public\"; cp /opt/emstudio-preview/* \"$public/\"; exec /docker-entrypoint.sh start"]
