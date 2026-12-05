import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ContactPage } from './ContactPage';

const SIGNED_OUT = { action: '/contact', sender: null, recaptchaSiteKey: null };
const SIGNED_IN = { ...SIGNED_OUT, sender: { name: 'Rivers Collective', email: 'rivers@example.org' } };

// The API calls the function its script names in "onload" once grecaptcha.render can be used.
function readyCallbackOf(script) {
	return window[new URL(script.src).searchParams.get('onload')];
}

function recaptchaScript() {
	return document.head.querySelector('script[data-recaptcha-api]');
}

function respond(status, body) {
	return vi.fn(async () => ({ ok: status < 400, status, json: async () => body }));
}

describe('ContactPage', () => {
	beforeEach(() => {
		window.CinemataAnalytics = { trackEvents: vi.fn() };
	});

	afterEach(() => {
		vi.unstubAllGlobals();
		delete window.CinemataAnalytics;
		delete window.grecaptcha;
		// Settles a load a test left waiting, once its page is gone, so the next test starts its own.
		cleanup();
		Object.keys(window)
			.filter((key) => key.startsWith('cmsRecaptchaApiReady'))
			.forEach((key) => {
				window[key]();
				delete window[key];
			});
		document.head.querySelectorAll('script[data-recaptcha-api]').forEach((script) => script.remove());
	});

	it('asks a visitor for a name, an email and a message, and names the curators address', () => {
		render(<ContactPage config={SIGNED_OUT} />);

		expect(screen.getByRole('heading', { name: 'Contact Us' })).toBeInTheDocument();
		expect(screen.getByText(/Send a message to the Cinemata team\. Or write to us at/)).toBeInTheDocument();
		expect(screen.getByRole('textbox', { name: 'Name' })).toBeRequired();
		expect(screen.getByRole('textbox', { name: 'Email' })).toBeRequired();
		expect(screen.getByRole('textbox', { name: 'Message' })).toBeInTheDocument();
		expect(screen.getByRole('link', { name: 'curators@cinemata.org' })).toHaveAttribute(
			'href',
			'mailto:curators@cinemata.org'
		);
	});

	it('shows a member which account the message comes from', () => {
		render(<ContactPage config={SIGNED_IN} />);

		expect(screen.queryByRole('textbox', { name: 'Email' })).toBeNull();
		expect(screen.queryByRole('textbox', { name: 'Name' })).toBeNull();
		expect(screen.getByText(/^Sending as/)).toHaveTextContent(
			'Sending as Rivers Collective (rivers@example.org). We will respond to this address.'
		);
	});

	it('lists every problem and sends nothing while a required field is empty', async () => {
		const fetch = respond(200, { success: true });
		vi.stubGlobal('fetch', fetch);
		const user = userEvent.setup();
		render(<ContactPage config={SIGNED_OUT} />);

		await user.click(screen.getByRole('button', { name: 'Submit' }));

		const alert = screen.getByRole('alert');
		expect(alert).toHaveTextContent('Your message wasn’t sent. Fix these and try again:');
		expect(alert).toHaveTextContent('Name: Enter your name.');
		expect(alert).toHaveTextContent('Email: Enter an email address, such as name@example.org.');
		expect(alert).toHaveTextContent('Message: Write a message.');
		expect(fetch).not.toHaveBeenCalled();
	});

	it('sends the message and names the reply address', async () => {
		const fetch = respond(200, {
			success: true,
			replyTo: 'dara@example.org',
			analytics_events: [{ name: 'contact_form_accepted' }],
		});
		vi.stubGlobal('fetch', fetch);
		const user = userEvent.setup();
		render(<ContactPage config={SIGNED_OUT} />);

		await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Dara');
		await user.type(screen.getByRole('textbox', { name: 'Email' }), 'dara@example.org');
		await user.type(screen.getByRole('textbox', { name: 'Message' }), 'Hello Cinemata');
		await user.click(screen.getByRole('button', { name: 'Submit' }));

		expect(await screen.findByRole('heading', { name: 'Message sent' })).toBeInTheDocument();
		expect(screen.getByText(/Thanks for contacting us/)).toHaveTextContent(
			'Thanks for contacting us. A curator replies to dara@example.org, usually within a few working days.'
		);
		const [url, request] = fetch.mock.calls[0];
		expect(url).toBe('/contact');
		expect(request.headers['X-Requested-With']).toBe('XMLHttpRequest');
		expect(request.body.get('name')).toBe('Dara');
		expect(request.body.get('from_email')).toBe('dara@example.org');
		expect(request.body.get('message')).toBe('Hello Cinemata');
		expect(window.CinemataAnalytics.trackEvents).toHaveBeenCalledWith([{ name: 'contact_form_accepted' }]);

		await user.click(screen.getByRole('button', { name: 'Send another message' }));

		expect(screen.getByRole('textbox', { name: 'Message' })).toHaveValue('');
		expect(screen.getByRole('textbox', { name: 'Email' })).toHaveValue('dara@example.org');
	});

	it('locks the message while it is sending', async () => {
		vi.stubGlobal(
			'fetch',
			vi.fn(() => new Promise(() => {}))
		);
		const user = userEvent.setup();
		render(<ContactPage config={SIGNED_IN} />);

		await user.type(screen.getByRole('textbox', { name: 'Message' }), 'Hello Cinemata');
		await user.click(screen.getByRole('button', { name: 'Submit' }));

		expect(screen.getByRole('textbox', { name: 'Message' })).toBeDisabled();
	});

	it('keeps sending off until reCAPTCHA is ready', async () => {
		render(<ContactPage config={{ ...SIGNED_IN, recaptchaSiteKey: 'sample-site-key' }} />);

		expect(screen.getByRole('button', { name: 'Submit' })).toBeDisabled();
		window.grecaptcha = { render: vi.fn(() => 3), getResponse: vi.fn(), reset: vi.fn() };
		act(() => readyCallbackOf(recaptchaScript())());

		await waitFor(() => expect(screen.getByRole('button', { name: 'Submit' })).toBeEnabled());
		expect(window.grecaptcha.render).toHaveBeenCalledWith(expect.any(HTMLElement), {
			sitekey: 'sample-site-key',
			size: 'normal',
		});
	});

	it('uses the compact reCAPTCHA widget when the form is narrower than the normal one', async () => {
		// At a 320px viewport the form is 256px wide; the normal widget needs 304px.
		const clientWidth = Object.getOwnPropertyDescriptor(Element.prototype, 'clientWidth');
		Object.defineProperty(HTMLFormElement.prototype, 'clientWidth', { configurable: true, get: () => 256 });
		window.grecaptcha = {
			ready: (callback) => callback(),
			render: vi.fn(() => 1),
			getResponse: vi.fn(),
			reset: vi.fn(),
		};
		try {
			render(<ContactPage config={{ ...SIGNED_IN, recaptchaSiteKey: 'sample-site-key' }} />);

			await waitFor(() =>
				expect(window.grecaptcha.render).toHaveBeenCalledWith(expect.any(HTMLElement), {
					sitekey: 'sample-site-key',
					size: 'compact',
				})
			);
		} finally {
			delete HTMLFormElement.prototype.clientWidth;
			if (clientWidth) Object.defineProperty(Element.prototype, 'clientWidth', clientWidth);
		}
	});

	it('offers a retry when reCAPTCHA does not load', async () => {
		const user = userEvent.setup();
		render(<ContactPage config={{ ...SIGNED_IN, recaptchaSiteKey: 'sample-site-key' }} />);
		const failed = document.head.querySelector('script[data-recaptcha-api]');

		act(() => failed.dispatchEvent(new Event('error')));
		expect(await screen.findByText(/reCAPTCHA could not load/)).toBeInTheDocument();
		await user.click(screen.getByRole('button', { name: 'Try again' }));

		const scripts = document.head.querySelectorAll('script[data-recaptcha-api]');
		expect(scripts).toHaveLength(1);
		expect(scripts[0]).not.toBe(failed);
		expect(screen.getByRole('button', { name: 'Submit' })).toBeDisabled();
	});

	it('offers a retry when reCAPTCHA never says it is ready', async () => {
		vi.useFakeTimers();
		try {
			render(<ContactPage config={{ ...SIGNED_IN, recaptchaSiteKey: 'sample-site-key' }} />);
			const readyCallback = readyCallbackOf(recaptchaScript());

			await act(() => vi.advanceTimersByTimeAsync(15000));
			expect(screen.getByText(/reCAPTCHA could not load/)).toBeInTheDocument();

			// The API calling back after the attempt gave up changes nothing.
			window.grecaptcha = { render: vi.fn(() => 3), getResponse: vi.fn(), reset: vi.fn() };
			await act(async () => readyCallback());
			expect(window.grecaptcha.render).not.toHaveBeenCalled();
			expect(screen.getByRole('button', { name: 'Submit' })).toBeDisabled();
			expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
		} finally {
			vi.useRealTimers();
		}
	});

	it('waits for the script of a retry, not a late callback from the first one', async () => {
		vi.useFakeTimers();
		try {
			render(<ContactPage config={{ ...SIGNED_IN, recaptchaSiteKey: 'sample-site-key' }} />);
			const first = recaptchaScript();
			await act(() => vi.advanceTimersByTimeAsync(15000));
			act(() => fireEvent.click(screen.getByRole('button', { name: 'Try again' })));
			const retry = recaptchaScript();

			window.grecaptcha = { render: vi.fn(() => 3), getResponse: vi.fn(), reset: vi.fn() };
			await act(async () => readyCallbackOf(first)());
			expect(window.grecaptcha.render).not.toHaveBeenCalled();
			expect(screen.getByRole('button', { name: 'Submit' })).toBeDisabled();

			await act(async () => readyCallbackOf(retry)());
			expect(window.grecaptcha.render).toHaveBeenCalledTimes(1);
			expect(screen.getByRole('button', { name: 'Submit' })).toBeEnabled();
		} finally {
			vi.useRealTimers();
		}
	});

	it('lists the errors the server returns', async () => {
		vi.stubGlobal(
			'fetch',
			respond(400, { success: false, errors: { from_email: ['Enter a valid email address.'] } })
		);
		const user = userEvent.setup();
		render(<ContactPage config={SIGNED_IN} />);

		await user.type(screen.getByRole('textbox', { name: 'Message' }), 'Hello Cinemata');
		await user.click(screen.getByRole('button', { name: 'Submit' }));

		expect(await screen.findByRole('alert')).toHaveTextContent('Email: Enter a valid email address.');
	});

	it('sends the reCAPTCHA answer when the site uses reCAPTCHA', async () => {
		const fetch = respond(200, { success: true, replyTo: 'rivers@example.org' });
		vi.stubGlobal('fetch', fetch);
		window.grecaptcha = {
			ready: (callback) => callback(),
			render: vi.fn(() => 7),
			getResponse: vi.fn(() => 'sample-answer'),
			reset: vi.fn(),
		};
		const user = userEvent.setup();
		render(<ContactPage config={{ ...SIGNED_IN, recaptchaSiteKey: 'sample-site-key' }} />);

		await user.type(screen.getByRole('textbox', { name: 'Message' }), 'Hello Cinemata');
		await user.click(screen.getByRole('button', { name: 'Submit' }));

		await screen.findByRole('heading', { name: 'Message sent' });
		expect(window.grecaptcha.render).toHaveBeenCalledWith(expect.any(HTMLElement), {
			sitekey: 'sample-site-key',
			size: 'normal',
		});
		expect(window.grecaptcha.getResponse).toHaveBeenCalledWith(7);
		expect(fetch.mock.calls[0][1].body.get('g-recaptcha-response')).toBe('sample-answer');
	});
});
