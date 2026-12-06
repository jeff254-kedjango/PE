// PersonId — a member as the backend names them: a Weespas user ID. Commerce holds no name or phone of a
// member and the console has no lookup for one, so the identifier is shown exactly as returned. "(you)" is
// added only by comparing with the caller's own id as returned by GET /me/memberships.
import React from 'react';

interface PersonIdProps {
  uuid: string | null | undefined;
  me?: string | null;
}

const PersonId: React.FC<PersonIdProps> = ({ uuid, me }) => {
  if (!uuid) return <>—</>;
  return (
    <span className="team__person">
      <code className="team__id">{uuid}</code>
      {me && uuid === me && <span className="team__you"> (you)</span>}
    </span>
  );
};

export default PersonId;
