/** Format cents as a price. */
export function formatMoney(cents: number): string {
  return (cents / 100).toFixed(2);
}

export function add(a: number, b: number): number {
  return a + b;
}
