import http from 'k6/http';
import { check } from 'k6';
import { Rate, Trend } from 'k6/metrics';

export const unexpected = new Rate('unexpected_responses');
export const cleanDuration = new Trend('clean_request_duration', true);
export const panDuration = new Trend('pan_request_duration', true);
export const streamTtfb = new Trend('stream_ttfb', true);
export const streamCompletion = new Trend('stream_completion', true);

const baseUrl = (__ENV.BASE_URL || 'http://host.docker.internal:8000').replace(/\/$/, '');

export function chat(prompt, options = {}) {
  const key = options.key || __ENV.GATEWAY_API_KEY;
  return http.post(
    `${baseUrl}/v1/chat/completions`,
    JSON.stringify({
      model: 'default',
      messages: [{ role: 'user', content: prompt }],
      stream: options.stream || false,
    }),
    {
      headers: {
        Authorization: `Bearer ${key}`,
        'Content-Type': 'application/json',
      },
      tags: { name: options.name || 'chat_completions' },
      timeout: '60s',
    },
  );
}

export function checkResponse(response, expectations, name) {
  const passed = check(response, expectations, name);
  unexpected.add(!passed);
  return passed;
}

export function responseErrorCode(response) {
  const body = response.json();
  return body && body.error ? body.error.code : undefined;
}

export function saveSummary(data) {
  return {
    [`/results/${__ENV.RESULT_FILE}`]: JSON.stringify(data, null, 2),
  };
}

export function endpoint(path) {
  return `${baseUrl}${path}`;
}
