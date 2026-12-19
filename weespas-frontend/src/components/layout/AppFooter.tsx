// AppFooter — the slim footer of the app surfaces (trade, storefronts, the business workspace, markets).
// The logo is the same wordmark + crosshair as the navbar; the marketing footer (contact form, quick links)
// stays on the marketing pages.
import React from 'react';
import { Link } from 'react-router';
import Icon from '../ui/Icon';
import './AppFooter.css';

const AppFooter: React.FC = () => (
  <footer className="app-footer" data-testid="app-footer">
    <div className="app-footer__inner">
      <Link to="/" className="app-footer__logo" aria-label="weespas — home">
        weespas<span className="brand-mark"><Icon name="crosshair" /></span>
      </Link>
      <nav className="app-footer__links" aria-label="Footer">
        <Link to="/trade">Trade</Link>
        <Link to="/trade/orders">My orders</Link>
        <Link to="/trade/sell">Sell on Weespas</Link>
        <Link to="/customer-care">Customer care</Link>
      </nav>
      <p className="app-footer__copy">© {new Date().getFullYear()} Weespas</p>
    </div>
  </footer>
);

export default AppFooter;
