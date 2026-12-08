import { QuoteGateway } from "./gateway";

export function formatAmount(amount: number): string {
  return (amount / 100).toFixed(2);
}

export async function displayQuote(region: string, weight: number) {
  const gateway = new QuoteGateway(region);
  const { amount } = await gateway.estimate(weight);
  return formatAmount(amount);
}
