FROM node:24.21.0-alpine@sha256:ebfe2f90462722a7a4de65e91990e97fe0d401c70e0e762c5b53302f905ec1c1
COPY runner.mjs /opt/fma/runner.mjs
COPY sdk.mjs /opt/fma/sdk.mjs
USER 10001:10001
WORKDIR /output
ENV NODE_OPTIONS=--max-old-space-size=384
ENTRYPOINT ["node", "/opt/fma/runner.mjs"]
