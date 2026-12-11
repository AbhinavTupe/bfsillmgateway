import { check } from 'k6';
import { chat, checkResponse, saveSummary, streamCompletion, streamTtfb } from './common.js';

export const options = {
  vus: 4,
  duration: '20s',
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  thresholds: {
    unexpected_responses: ['rate<0.01'],
    stream_ttfb: ['p(95)<2000'],
    stream_completion: ['p(95)<5000'],
    http_req_duration: ['p(95)<5000'],
  },
};

export default function () {
  const response = chat('Give three brief tips for writing clear documentation.', {
    stream: true,
    name: 'streaming_chat',
  });
  const done = response.body && response.body.includes('[DONE]');
  checkResponse(
    response,
    {
      'stream completes successfully': (r) => r.status === 200,
      'SSE terminator is present': () => done,
    },
    'streaming',
  );
  streamTtfb.add(response.timings.waiting);
  streamCompletion.add(response.timings.duration);
}

export function handleSummary(data) {
  return saveSummary(data);
}
