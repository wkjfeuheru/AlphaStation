FROM node:24-alpine
WORKDIR /app/services/iwencai-mcp
COPY services/iwencai-mcp/package*.json ./
RUN npm ci --omit=dev --ignore-scripts && npm cache clean --force
COPY services/iwencai-mcp/*.mjs services/iwencai-mcp/UPSTREAM.md ./
COPY src/finance_multiagent/application/sources/iwencai_tools.json /app/src/finance_multiagent/application/sources/iwencai_tools.json
USER node
EXPOSE 8080
CMD ["node", "server.mjs"]
