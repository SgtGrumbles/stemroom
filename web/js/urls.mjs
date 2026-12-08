// Same-origin URLs: the app, API, artwork and audio are all served by the Stemroom server.
export function appUrl(path) {
  if (typeof path !== 'string' || !path.startsWith('/') || path.startsWith('//')) return path;
  return new URL(path, location.origin).href;
}
