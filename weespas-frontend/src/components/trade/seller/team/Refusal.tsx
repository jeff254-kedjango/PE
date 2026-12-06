// Refusal — how every staff-and-roles screen shows what the backend answered when it said no (or could not
// be reached). One alert, one plain sentence (teamText.refusalMessage), the backend's code kept on the
// element for support and tests.
import React from 'react';
import { refusalCode, refusalMessage, type RefusalContext } from './teamText';

interface RefusalProps {
  error: unknown;
  /** Leading words, e.g. "Couldn’t load the members." */
  lead?: string;
  context?: RefusalContext;
}

const Refusal: React.FC<RefusalProps> = ({ error, lead, context }) => (
  <p className="team__refusal" role="alert" data-testid="team-refusal" data-code={refusalCode(error)}>
    {lead ? `${lead} ` : ''}{refusalMessage(error, context)}
  </p>
);

export default Refusal;
