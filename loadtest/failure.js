import { check } from 'k6';
import { Rate } from 'k6/metrics';
import { chat, checkResponse, responseErrorCode, saveSummary } from './common.js';

const failoverToLocal = new Rate('standard_failover_to_local');
const sensitiveLocalOnly = new Rate('sensitive_local_only');
const sensitiveNoEligible = new Rate('sensitive_no_eligible_provider');
const standardRecovered = new Rate('standard_recovered');

export const options = {
  vus: 2,
  duration: '12s',
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  thresholds: {
    unexpected_responses: ['rate<0.01'],
    ...( __ENV.FAILURE_PHASE === 'cloud-down'
      ? {
          standard_failover_to_local: ['rate>0.5'],
          sensitive_local_only: ['rate>0.99'],
        }
      : {}),
    ...( __ENV.FAILURE_PHASE === 'local-down'
      ? { sensitive_no_eligible_provider: ['rate>0.99'] }
      : {}),
    ...( __ENV.FAILURE_PHASE === 'recovery'
      ? { standard_recovered: ['rate>0.99'] }
      : {}),
  },
};

export default function () {
  const phase = __ENV.FAILURE_PHASE;
  if (phase === 'cloud-down') {
    const standard = chat('Explain a simple way to track project progress.', {
      name: 'failure_standard_cloud_down',
    });
    const standardPassed =
      standard.status === 200 && standard.headers['X-Gateway-Provider'] === 'mock-local';
    failoverToLocal.add(standardPassed);
    checkResponse(
      standard,
      { 'STANDARD request fails over to mock-local': () => standardPassed },
      'cloud-failure',
    );

    const sensitive = chat('Classify this synthetic payment card: 4111111111111111.', {
      name: 'failure_sensitive_cloud_down',
    });
    const provider = sensitive.headers['X-Gateway-Provider'];
    const localOnly = provider !== 'mock-cloud';
    sensitiveLocalOnly.add(localOnly);
    checkResponse(
      sensitive,
      {
        'SENSITIVE request succeeds locally': (r) => r.status === 200,
        'SENSITIVE request never selects mock-cloud': () => localOnly,
      },
      'sensitive-routing',
    );
  } else if (phase === 'local-down') {
    const sensitive = chat('Classify this synthetic payment card: 4111111111111111.', {
      name: 'failure_sensitive_local_down',
    });
    const noEligible =
      sensitive.status === 503 && responseErrorCode(sensitive) === 'no_eligible_provider';
    sensitiveNoEligible.add(noEligible);
    checkResponse(
      sensitive,
      {
        'SENSITIVE request returns no_eligible_provider': () => noEligible,
        'SENSITIVE request never selects mock-cloud': () =>
          sensitive.headers['X-Gateway-Provider'] !== 'mock-cloud',
      },
      'sensitive-provider-down',
    );
  } else if (phase === 'recovery') {
    const standard = chat('Explain a simple way to track project progress.', {
      name: 'failure_standard_recovery',
    });
    const recovered =
      standard.status === 200 && standard.headers['X-Gateway-Provider'] === 'mock-cloud';
    standardRecovered.add(recovered);
    checkResponse(
      standard,
      { 'STANDARD request recovers through mock-cloud': () => recovered },
      'provider-recovery',
    );
  } else {
    check({ phase }, { 'failure phase is configured': () => false }, 'failure-configuration');
  }
}

export function handleSummary(data) {
  return saveSummary(data);
}
