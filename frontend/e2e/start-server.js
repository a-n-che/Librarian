import { createServer } from 'vite'

export default async function startServer(config) {
  const url = new URL(config.projects[0].use.baseURL)
  const server = await createServer({
    server: { host: url.hostname, port: Number(url.port), strictPort: true },
  })
  await server.listen()
  return async () => {
    await server.close()
  }
}
