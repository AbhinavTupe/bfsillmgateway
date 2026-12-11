import { check } from 'k6';
import { Rate } from 'k6/metrics';
import { chat, checkResponse, saveSummary } from './common.js';

const localProvider = new Rate('local_provider');

export const options = {
  vus: 6,
  duration: '20s',
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  thresholds: {
    unexpected_responses: ['rate<0.01'],
    local_provider: ['rate>0.99'],
    http_req_duration: ['p(95)<2000', 'p(99)<3000'],
  },
};

export default function () {
  const response = chat('In one sentence, explain why regular backups matter.', {
    name: 'baseline_normal_prompt',
  });
  checkResponse(response, { 'normal prompt succeeds': (r) => r.status === 200 }, 'baseline');
  localProvider.add(response.headers['X-Gateway-Provider'] === 'mock-local');
}

export function handleSummary(data) {
  return saveSummary(data);
}
