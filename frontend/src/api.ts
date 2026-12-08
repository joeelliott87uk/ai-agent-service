export async function getHealth(): Promise<{ status: string }> {
  const response = await fetch('/api/health');
  if (!response.ok) throw new Error('API unavailable');
  return response.json();
}
export async function getChat(message: string, history: { role: string; content: string }[]): Promise<{ text: string; image: string | null }> {
  const response = await fetch('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message: message, history: history }),
  });
  if (!response.ok) throw new Error('Chat request failed');
  const data = await response.json();
  return { text: data.response, image: data.image };
}