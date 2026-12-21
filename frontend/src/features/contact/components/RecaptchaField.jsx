import { useEffect, useRef, useState } from 'react';
import { Button } from '../../shared/components';

// cms/csp.py allows scripts from www.google.com/recaptcha/, so the page can load the API itself.
// With render=explicit, the API calls the onload function once grecaptcha.render can be used.
// The normal widget is 304px wide; a narrower form gets the compact one, so the panel does not clip it.
const NORMAL_WIDGET_WIDTH = 304;
const READY_CALLBACK = 'cmsRecaptchaApiReady';
const RECAPTCHA_API = 'https://www.google.com/recaptcha/api.js';
// A script that loads but never calls back would keep Submit disabled, so an attempt gives up and offers a retry.
const LOAD_TIMEOUT_MS = 15000;

let pendingLoad = null;
let attempts = 0;

function loadRecaptcha() {
	if (window.grecaptcha?.render) return Promise.resolve(window.grecaptcha);
	if (pendingLoad) return pendingLoad;
	pendingLoad = new Promise((resolve, reject) => {
		// A script that failed once is removed, so a retry fetches the API again.
		document.querySelectorAll('script[data-recaptcha-api]').forEach((script) => script.remove());
		const script = document.createElement('script');
		// Each attempt names its own callback, so a late callback from an earlier script cannot finish this one.
		attempts += 1;
		const readyCallback = `${READY_CALLBACK}${attempts}`;
		let settled = false;
		// The first outcome wins; a callback that arrives after the attempt gave up changes nothing.
		const settle = (outcome) => {
			if (settled) return;
			settled = true;
			window.clearTimeout(deadline);
			pendingLoad = null;
			outcome();
		};
		const fail = (message) =>
			settle(() => {
				script.remove();
				reject(new Error(message));
			});
		const deadline = window.setTimeout(() => fail('The reCAPTCHA API did not load in time.'), LOAD_TIMEOUT_MS);
		window[readyCallback] = () => settle(() => resolve(window.grecaptcha));
		script.src = `${RECAPTCHA_API}?onload=${readyCallback}&render=explicit`;
		script.async = true;
		script.dataset.recaptchaApi = '';
		script.addEventListener('error', () => fail('The reCAPTCHA API did not load.'));
		document.head.appendChild(script);
	});
	return pendingLoad;
}

export function RecaptchaField({ siteKey, widgetRef, onReadyChange }) {
	const containerRef = useRef(null);
	const [attempt, setAttempt] = useState(0);
	const [failed, setFailed] = useState(false);

	useEffect(() => {
		let cancelled = false;
		loadRecaptcha().then(
			(grecaptcha) => {
				if (cancelled || !containerRef.current) return;
				if (!containerRef.current.childElementCount) {
					const formWidth = containerRef.current.closest('form')?.clientWidth || window.innerWidth;
					const size = formWidth < NORMAL_WIDGET_WIDTH ? 'compact' : 'normal';
					widgetRef.current = grecaptcha.render(containerRef.current, { sitekey: siteKey, size });
				}
				onReadyChange(true);
			},
			() => {
				if (!cancelled) setFailed(true);
			}
		);
		return () => {
			cancelled = true;
		};
	}, [attempt, onReadyChange, siteKey, widgetRef]);

	return (
		<div>
			<div ref={containerRef} />
			{failed ? (
				<div className="mt-2 flex flex-wrap items-center gap-3">
					<p className="body-body-14-regular m-0 text-text-danger">
						reCAPTCHA could not load. Check your connection and try again.
					</p>
					<Button
						type="button"
						variant="secondary-outline"
						size="sm"
						onClick={() => {
							setFailed(false);
							setAttempt((count) => count + 1);
						}}
					>
						Try again
					</Button>
				</div>
			) : null}
		</div>
	);
}
