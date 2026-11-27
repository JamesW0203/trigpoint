import { useState } from "react";
import { getStore } from "./utils";
import { Button } from "@/components/Button";
import { api, Client, http } from "./api";
import * as utils from "./utils";

export default function App() {
  const [n, setN] = useState(0);
  const client = new Client();
  client.get("/me");
  api.list();
  http("GET", "/ping");
  return <Button label={utils.format(n)} onClick={() => setN(n + 1)} />;
}

/** `store` has no annotation: only its declared return type says it is a Store. */
export function readSetting(key: string) {
  const store = getStore();
  return store.get(key);
}
