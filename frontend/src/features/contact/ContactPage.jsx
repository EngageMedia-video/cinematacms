import { QueryClientProvider } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { Button, EditorField, TextField } from '../shared/components';
import contactRing from './assets/contact-ring.svg';
import verifyEmailIcon from './assets/verify-email.svg';
import { RecaptchaField } from './components/RecaptchaField';
import { useSendMessage } from './hooks/useSendMessage';
import { readContactConfig } from './pageConfig';
import contactQueryClient from './queryClient';

const LABELS = { name: 'Name', from_email: 'Email', message: 'Message', captcha: 'reCAPTCHA' };
const EMPTY = { name: '', from_email: '', message: '' };

function fieldError(name, value, signedIn) {
	const text = (value || '').trim();
	if (name === 'name' && !signedIn && !text) return 'Enter your name.';
	if (name === 'from_email' && !signedIn && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(text)) {
		return 'Enter an email address, such as name@example.org.';
	}
	if (name === 'message' && !text) return 'Write a message.';
	return '';
}

function ContactForm({ config }) {
	const signedIn = Boolean(config.sender);
	const [values, setValues] = useState(EMPTY);
	const [touched, setTouched] = useState({});
	const [serverErrors, setServerErrors] = useState({});
	const [problems, setProblems] = useState([]);
	const [sentTo, setSentTo] = useState('');
	// Sending waits for the reCAPTCHA widget when the site uses one.
	const [recaptchaReady, setRecaptchaReady] = useState(!config.recaptchaSiteKey);
	const recaptchaRef = useRef(null);
	const send = useSendMessage(config.action);

	function setValue(name, value) {
		setValues((current) => ({ ...current, [name]: value }));
		setServerErrors((current) => ({ ...current, [name]: '' }));
		setProblems([]);
	}

	function errorFor(name) {
		return (touched[name] && fieldError(name, values[name], signedIn)) || serverErrors[name] || '';
	}

	function touch(name) {
		setTouched((current) => ({ ...current, [name]: true }));
	}

	function handleSubmit(event) {
		event.preventDefault();
		setTouched({ name: true, from_email: true, message: true });
		const found = ['name', 'from_email', 'message']
			.map((name) => [name, fieldError(name, values[name], signedIn)])
			.filter(([, error]) => error)
			.map(([name, error]) => `${LABELS[name]}: ${error}`);
		if (found.length) {
			setProblems(found);
			return;
		}

		const body = new FormData();
		body.set('message', values.message);
		if (!signedIn) {
			body.set('name', values.name);
			body.set('from_email', values.from_email);
		}
		if (config.recaptchaSiteKey && window.grecaptcha) {
			body.set('g-recaptcha-response', window.grecaptcha.getResponse(recaptchaRef.current));
		}

		send.mutate(body, {
			onSuccess: (data) => {
				setProblems([]);
				setSentTo(data.replyTo || (signedIn ? config.sender.email : values.from_email.trim()));
			},
			onError: (error) => {
				if (config.recaptchaSiteKey) window.grecaptcha?.reset(recaptchaRef.current);
				if (!error.fieldErrors) {
					setProblems(['The message could not be sent. Check your connection and try again.']);
					return;
				}
				setServerErrors(
					Object.fromEntries(Object.entries(error.fieldErrors).map(([name, messages]) => [name, messages[0]]))
				);
				setProblems(
					Object.entries(error.fieldErrors).flatMap(([name, messages]) =>
						messages.map((message) => (LABELS[name] ? `${LABELS[name]}: ${message}` : message))
					)
				);
			},
		});
	}

	if (sentTo) {
		return (
			<div role="status" className="relative z-10 flex w-full flex-col items-center gap-6 text-center">
				<h2 className="heading-h6-20-medium m-0 text-text-strong">Message sent</h2>
				<p className="body-body-16-regular m-0 text-text-muted">
					Thanks for contacting us. A curator replies to{' '}
					<span className="font-bold text-text-strong">{sentTo}</span>, usually within a few working days.
				</p>
				<Button
					type="button"
					variant="secondary-outline"
					onClick={() => {
						setSentTo('');
						setValues((current) => ({ ...current, message: '' }));
						setTouched({});
					}}
				>
					Send another message
				</Button>
			</div>
		);
	}

	return (
		<form noValidate className="relative z-10 w-full" onSubmit={handleSubmit}>
			{/* Locked while sending, so an edit cannot be lost when the sent message clears. */}
			<fieldset disabled={send.isPending} className="m-0 flex min-w-0 flex-col gap-6 border-0 p-0">
				{/* TextField keeps 16px under its underline, which spaces the fields as the design does. */}
				<div className="flex w-full flex-col">
					{signedIn ? (
						<p className="body-body-16-regular m-0 mb-3 text-text-muted">
							Sending as <span className="font-bold text-text-strong">{config.sender.name}</span> (
							{config.sender.email}). We will respond to this address.
						</p>
					) : (
						<>
							<TextField
								className="w-full"
								transparent
								id="id_name"
								name="name"
								label={LABELS.name}
								required
								placeholder="Write here..."
								autoComplete="name"
								value={values.name}
								invalid={Boolean(errorFor('name'))}
								helperText={errorFor('name')}
								onChange={(event) => setValue('name', event.target.value)}
								onBlur={() => touch('name')}
							/>
							<TextField
								className="w-full"
								transparent
								id="id_from_email"
								name="from_email"
								type="email"
								label={LABELS.from_email}
								required
								placeholder="Write here..."
								autoComplete="email"
								value={values.from_email}
								invalid={Boolean(errorFor('from_email'))}
								helperText={errorFor('from_email')}
								onChange={(event) => setValue('from_email', event.target.value)}
								onBlur={() => touch('from_email')}
							/>
						</>
					)}
					<EditorField
						className="w-full"
						id="id_message"
						name="message"
						label={LABELS.message}
						required
						placeholder="Write here..."
						rows={4}
						value={values.message}
						invalid={Boolean(errorFor('message'))}
						helperText={errorFor('message')}
						onChange={(event) => setValue('message', event.target.value)}
						onBlur={() => touch('message')}
					/>
				</div>

				{problems.length ? (
					<div
						role="alert"
						className="body-body-14-regular rounded-xl bg-bg-danger-subtle px-5 py-4 text-left text-text-danger"
					>
						<p className="body-body-14-bold m-0">Your message wasn’t sent. Fix these and try again:</p>
						<ul className="m-0 mt-2 pl-5">
							{problems.map((problem) => (
								<li key={problem}>{problem}</li>
							))}
						</ul>
					</div>
				) : null}

				<div className="flex w-full flex-wrap items-end justify-between gap-4">
					{config.recaptchaSiteKey ? (
						<RecaptchaField
							siteKey={config.recaptchaSiteKey}
							widgetRef={recaptchaRef}
							onReadyChange={setRecaptchaReady}
						/>
					) : null}
					<Button
						type="submit"
						variant="primary"
						className="ml-auto"
						disabled={send.isPending || !recaptchaReady}
					>
						{send.isPending ? 'Sending…' : 'Submit'}
					</Button>
				</div>
			</fieldset>
		</form>
	);
}

export function ContactPage({ config }) {
	const pageConfig = config ?? readContactConfig();
	return (
		<QueryClientProvider client={contactQueryClient}>
			<div className="relative isolate px-4 pt-12 pb-12 text-text-strong sm:px-6 lg:px-8 lg:pt-[88px]">
				<section
					aria-labelledby="contact-title"
					className="relative z-10 mx-auto flex w-full max-w-[640px] flex-col items-center gap-6 overflow-hidden rounded-2xl bg-[linear-gradient(113deg,var(--bg-surface)_34%,var(--bg-page)_116%)] p-4 sm:p-6"
				>
					{/* The corner ripple art is light-toned, as in the dark design; invert it in light mode. */}
					<img
						src={contactRing}
						alt=""
						aria-hidden="true"
						width={298}
						height={295}
						className="pointer-events-none absolute right-[-130px] bottom-[-120px] max-w-none invert dark:invert-0"
					/>
					<header className="relative z-10 flex w-full max-w-[502px] flex-col items-center gap-2 text-center">
						<img src={verifyEmailIcon} alt="" aria-hidden="true" width={70} height={70} />
						<div className="flex flex-col items-center gap-3">
							<h1 id="contact-title" className="heading-h4-32-medium m-0 text-text-strong">
								Contact Us
							</h1>
							<p className="body-body-16-regular m-0 text-text-muted">
								Send a message to the Cinemata team. Or write to us at{' '}
								<a
									href="mailto:curators@cinemata.org"
									className="rounded-[2px] text-text-link no-underline hover:text-text-link-hover hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring-focus"
								>
									curators@cinemata.org
								</a>
							</p>
						</div>
					</header>
					<ContactForm config={pageConfig} />
				</section>
			</div>
		</QueryClientProvider>
	);
}
