export default function send(method: string, url: string) {
  return fetch(url, { method });
}
