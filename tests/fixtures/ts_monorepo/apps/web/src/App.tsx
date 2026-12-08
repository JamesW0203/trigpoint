import { formatMoney } from "@shared/money";

function Price(props: { cents: number }) {
  return <span>{formatMoney(props.cents)}</span>;
}

export default function App() {
  return <Price cents={100} />;
}
