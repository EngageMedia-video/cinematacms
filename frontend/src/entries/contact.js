import { renderPage } from '../static/js/_helpers.js';

import('../features/contact').then(({ ContactPage }) => {
	renderPage('page-contact', ContactPage);
});
