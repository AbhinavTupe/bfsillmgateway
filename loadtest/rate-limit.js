import { check } from 'k6';
import { Rate } from 'k6/metrics';
import { chat, checkResponse, saveSummary } from './common.js';

const rateLimited = new Rate('rate_limited_responses');
const isolatedTeamSuccess = new Rate('isolation_team_success');
const retryAfterPresent = new Rate('retry_after_present');

export const options = {
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  scenarios: {
    pressure: {
      executor: 'ramping-arrival-rate',
      startRate: 1,
      timeUnit: '1s',
      preAllocatedVUs: 20,
      maxVUs: 40,
      stages: [
        { target: 12, duration: '2s' },
        { target: 12, duration: '12s' },
        { target: 0, duration: '1s' },
      ],
      exec: 'limitedTeam',
    },
    other_team: {
      executor: 'constant-arrival-rate',
      rate: 1,
      timeUnit: '1s',
      duration: '15s',
      preAllocatedVUs: 2,
      maxVUs: 4,
      exec: 'otherTeam',
    },
  },
  thresholds: {
    rate_limited_responses: ['rate>0.5'],
    isolation_team_success: ['rate>0.99'],
    retry_after_present: ['rate>0.99'],
    unexpected_responses: ['rate<0.01'],
  },
};

export function limitedTeam() {
  const response = chat('What is a sensible way to organize project notes?', {
    name: 'rate_limit_target_team',
  });
  const limited = response.status === 429;
  rateLimited.add(limited);
  retryAfterPresent.add(!limited || Boolean(response.headers['Retry-After']));
  const valid = response.status === 200 || limited;
  checkResponse(response, { 'target is either accepted or rate-limited': () => valid }, 'rate-limit');
  check(response, { '429 includes Retry-After': () => !limited || Boolean(response.headers['Retry-After']) });
}

export function otherTeam() {
  const response = chat('Return a short greeting.', {
    key: __ENV.ISOLATION_API_KEY,
    name: 'rate_limit_isolation_team',
  });
  const success = response.status === 200;
  isolatedTeamSuccess.add(success);
  checkResponse(response, { 'unpressured team remains available': () => success }, 'tenant-isolation');
}

export function handleSummary(data) {
  return saveSummary(data);
}
