// A labelled text / number / time / date field in the seller-form style — every control has an accessible
// name (its <label>), and a hint when the backend's rule is worth saying before it refuses.
import React from 'react';

interface OpsFieldProps extends Omit<React.InputHTMLAttributes<HTMLInputElement>, 'onChange' | 'value' | 'id'> {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  hint?: string;
  narrow?: boolean;
}

const OpsField: React.FC<OpsFieldProps> = ({ id, label, value, onChange, hint, narrow, type = 'text', ...rest }) => (
  <div className={`seller-field${narrow ? ' seller-field--narrow' : ''}`}>
    <label htmlFor={id}>{label}{hint && <span className="seller-field__hint"> ({hint})</span>}</label>
    <input id={id} type={type} value={value} onChange={(e) => onChange(e.target.value)} {...rest} />
  </div>
);

export default OpsField;
