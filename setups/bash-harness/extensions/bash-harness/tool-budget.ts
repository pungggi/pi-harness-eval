import type { AgentMessage } from '@earendil-works/pi-agent-core';

export function conversationTokens(messages: AgentMessage[], estimate: (message: AgentMessage) => number) {
  let tokens = 0;
  for (const m of messages) {
    if (m.role !== 'user' && m.role !== 'assistant') continue;
    if (typeof m.content === 'string') tokens += estimate(m);
    else tokens += estimate({ ...m, content: m.content.filter(b => b.type === 'text') });
  }
  return tokens;
}

export function toolBudget(messages: AgentMessage[], limit: number,
  estimate: (message: AgentMessage) => number, refs: Map<string, string>) {
  const graceFor = (n: number) => n >= 3 * limit ? 1 : n >= 2 * limit ? 5 : 10;
  let tokens = 0, cutoff = 0, remaining = 0;
  let boundary = 0, reserved = 0, lastRef = '', through = '';
  // Replay completed LLM turns, grouping parallel calls with all their results.
  for (let i = 0; i < messages.length; i++) {
    const m = messages[i];
    if (m.role === 'custom' && m.customType === 'tool-purge') {
      cutoff = i + 1;
      tokens = remaining = 0;
      lastRef = '';
      continue;
    }
    if (m.role !== 'assistant') continue;
    const calls = m.content.filter(b => b.type === 'toolCall');
    if (calls.length) tokens += estimate({ ...m, content: calls });
    while (messages[i + 1]?.role === 'toolResult') {
      const result = messages[++i];
      tokens += estimate(result);
      if (result.role === 'toolResult') lastRef = refs.get(result.toolCallId)?.split(' ').at(-1) ?? lastRef;
    }

    if (remaining && --remaining === 0) {
      cutoff = boundary;
      tokens -= reserved;
      if (lastRef === through) lastRef = '';
    }
    if (tokens >= limit) {
      const grace = graceFor(tokens);
      if (!remaining || grace < graceFor(reserved)) {
        boundary = i + 1;
        reserved = tokens;
        through = lastRef;
        remaining = remaining ? Math.min(remaining, grace) : grace;
      }
    }
  }
  if (!cutoff && !remaining) return { messages, tokens, remaining };

  const kept: AgentMessage[] = [];
  const ids: string[] = [];
  for (const m of messages.slice(0, cutoff)) {
    if (m.role === 'custom' && m.customType === 'tool-purge') continue;
    if (m.role === 'toolResult') {
      const ref = refs.get(m.toolCallId);
      if (ref) ids.push(ref);
    } else if (m.role === 'assistant') {
      const content = m.content.filter(b => b.type === 'text');
      if (content.length) kept.push({ ...m, content });
    } else kept.push(m);
  }
  if (ids.length) kept.push({
    role: 'custom', customType: 'tool-refs', display: false, timestamp: messages[cutoff - 1].timestamp,
    content: `Previous harness outputs (#!read): ${ids.join(' ')}`,
  });
  kept.push(...messages.slice(cutoff));
  if (remaining) {
    const when = remaining === 1 ? 'next turn' : `in ${remaining} turns`;
    const text = `\n[tool purge: ${tokens}/${limit}, ${when}${through ? `, through ${through}` : ''}]`;
    const last = kept.at(-1)!;
    if (last.role === 'toolResult') {
      kept[kept.length - 1] = { ...last, content: [...last.content, { type: 'text', text }] };
    } else kept.push({ role: 'custom', customType: 'tool-warning', display: false, timestamp: last.timestamp, content: text });
  }
  return { messages: kept, tokens, remaining };
}
