import { slugify } from "@acme/shared";

type Props = { label: string; onClick?: () => void };

export const Button = ({ label, onClick }: Props) => (
  <button id={slugify(label)} onClick={onClick}>
    {label}
  </button>
);
