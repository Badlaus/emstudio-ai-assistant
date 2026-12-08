FROM docker.n8n.io/n8nio/n8n:2.49.7
COPY --chown=node:node workflows/emstudio-*.json /opt/emstudio/
COPY --chown=node:node guide.html /opt/emstudio/guide.html
COPY --chown=node:node scripts/publish-and-start.sh /opt/emstudio/publish-and-start.sh
