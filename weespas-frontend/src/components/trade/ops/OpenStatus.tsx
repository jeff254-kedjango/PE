// "Open now" and the next change, exactly as the SERVER evaluated them (shop-operations.md §4.7). This
// component computes nothing from the schedule or the device clock: an unconfigured shop is "hours not
// set", never "closed", because that is what the service reports.
import React from 'react';
import type { OpeningStatus } from '../../../api/shopOperations';
import { formatWhen } from '../seller/team/teamText';
import { localStamp } from './opsText';

const OpenStatus: React.FC<{ status: OpeningStatus }> = ({ status }) => {
  const label = status.state === 'open' ? 'Open now' : status.state === 'closed' ? 'Closed now' : 'Opening hours not set';
  return (
    <p className="ops__status" data-testid="open-status" data-state={status.state}>
      <strong>{label}</strong>
      {status.next_change_local && (
        <span data-testid="open-status-next">
          {' · '}{status.state === 'open' ? 'closes' : 'opens'} {localStamp(status.next_change_local)} ({status.timezone})
        </span>
      )}
      {status.state !== 'unknown' && !status.next_change_local && <span> · no change in the next 14 days</span>}
      <span className="team__sub">As reported by the service at {formatWhen(status.evaluated_at)}.</span>
    </p>
  );
};

export default OpenStatus;
