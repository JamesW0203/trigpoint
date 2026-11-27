export function format(value: number): string {
  return pad(value.toFixed(2));
}

function pad(s: string) {
  return s.padStart(8);
}

export class Store {
  get(key: string) {
    return localStorage.getItem(key);
  }
}

export function getStore(): Store {
  return new Store();
}
