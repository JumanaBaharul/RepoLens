export async function requestQuote(weight: number) {
  const response = await fetch(`/quote?weight=${weight}`);
  return response.json();
}
