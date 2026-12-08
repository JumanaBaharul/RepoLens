import { requestQuote } from "./client";

export class QuoteGateway {
  constructor(region) {
    this.region = region;
  }

  async estimate(weight) {
    const quote = await requestQuote(weight);
    return { region: this.region, amount: quote.amount };
  }
}
