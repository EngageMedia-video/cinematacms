import { useEffect, useRef } from 'react';

// cms/csp.py allows scripts from www.google.com/recaptcha/, so the page can load the API itself.
const RECAPTCHA_SCRIPT = 'https://www.google.com/recaptcha/api.js?render=explicit';

function loadRecaptcha() {
	if (window.grecaptcha?.render) return Promise.resolve(window.grecaptcha);
	return new Promise((resolve) => {
		let script = document.querySelector(`script[src="${RECAPTCHA_SCRIPT}"]`);
		if (!script) {
			script = document.createElement('script');
			script.src = RECAPTCHA_SCRIPT;
			script.async = true;
			document.head.appendChild(script);
		}
		script.addEventListener('load', () => window.grecaptcha.ready(() => resolve(window.grecaptcha)));
	});
}

export function RecaptchaField({ siteKey, widgetRef }) {
	const containerRef = useRef(null);

	useEffect(() => {
		let cancelled = false;
		loadRecaptcha().then((grecaptcha) => {
			grecaptcha.ready(() => {
				if (cancelled || !containerRef.current || containerRef.current.childElementCount) return;
				widgetRef.current = grecaptcha.render(containerRef.current, { sitekey: siteKey });
			});
		});
		return () => {
			cancelled = true;
		};
	}, [siteKey, widgetRef]);

	return <div ref={containerRef} />;
}
