import express from "express";
import { formatMoney, Logger } from "@demo/shared";
import { OrderService } from "@/orders/service";
import { router } from "./http";

const app = express();

export function start(): void {
  const logger = new Logger();
  const service = new OrderService();
  logger.log(formatMoney(service.total()));
  router.get("/orders", () => service.get());
  app.listen(3000);
}
