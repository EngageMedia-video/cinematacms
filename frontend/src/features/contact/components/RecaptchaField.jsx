import { useEffect, useRef, useState } from 'react';
import { Button } from '../../shared/components';

// cms/csp.py allows scripts from www.google.com/recaptcha/, so the page can load the API itself.
// With render=explicit, the API calls the onload function once grecaptcha.render can be used.
// The normal widget is 304px wide; a narrower form gets the compact one, so the panel does not clip it.
const NORMAL_WIDGET_WIDTH = 304;
const READY_CALLBACK = 'cmsRecaptchaApiReady';
const RECAPTCHA_SCRIPT = `https://www.google.com/recaptcha/api.js?onload=${READY_CALLBACK}&render=explicit`;

let pendingLoad = null;

function loadRecaptcha() {
	if (window.grecaptcha?.render) return Promise.resolve(window.grecaptcha);
	if (pendingLoad) return pendingLoad;
	pendingLoad = new Promise((resolve, reject) => {
		// A script that failed once is removed, so a retry fetches the API again.
		document.querySelectorAll('script[data-recaptcha-api]').forEach((script) => script.remove());
		window[READY_CALLBACK] = () => {
			pendingLoad = null;
			resolve(window.grecaptcha);
		};
		const script = document.createElement('script');
		script.src = RECAPTCHA_SCRIPT;
		script.async = true;
		script.dataset.recaptchaApi = '';
		script.addEventListener('error', () => {
			script.remove();
			pendingLoad = null;
			reject(new Error('The reCAPTCHA API did not load.'));
		});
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
