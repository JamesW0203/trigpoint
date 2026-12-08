import { BaseService } from "./base";

export class OrderService extends BaseService {
  total(): number {
    this.validate();
    return 100;
  }

  get(): number {
    return this.total();
  }

  handle = async (): Promise<number> => this.total();
}

export const createOrder = (service: OrderService) => service.total();

export function summarize(values: number[]): number {
  const add = (a: number, b: number) => a + b;
  return values.reduce(add, 0) + add(1, 2);
}
