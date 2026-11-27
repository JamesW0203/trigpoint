import { useState } from "react";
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
