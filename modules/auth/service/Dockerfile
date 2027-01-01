# The login service of the installer's auth module. Built in CI and shipped as
# ``auth-image.tar.gz``; the server never builds it.
FROM node:22-alpine
ENV NODE_ENV=production
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force
COPY src ./src
COPY bin ./bin
COPY migrations ./migrations
COPY static ./static
USER node
EXPOSE 2590 2591
# ``--max-old-space-size`` keeps the heap well inside the container's memory limit.
CMD ["node", "--max-old-space-size=160", "src/main.js"]
