/** Thin HTTP client used by the UI. */
import send from "./http";

export class Base {
  request(method: string, url: string) {
    return send(method, url);
  }
}

export class Client extends Base {
  get(url: string) {
    return this.request("GET", url);
  }
  request(method: string, url: string) {
    console.log(method, url);
    return super.request(method, url);
  }
}

export const api = {
  list() {
    return new Client().get("/items");
  },
  create: async (name: string) => send("POST", `/items/${name}`),
};
