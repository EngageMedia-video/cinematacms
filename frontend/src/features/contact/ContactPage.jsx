import { QueryClientProvider } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { FieldGroup } from '../add-media/single-upload/components/FieldGroup';
import { Button, EditorField, TextField } from '../shared/components';
import { RecaptchaField } from './components/RecaptchaField';
import { useSendMessage } from './hooks/useSendMessage';
import { readContactConfig } from './pageConfig';
import contactQueryClient from './queryClient';

const LABELS = { name: 'Your name', from_email: 'Your email', message: 'Message', captcha: 'reCAPTCHA' };
const EMPTY = { name: '', from_email: '', message: '' };

function fieldError(name, value, signedIn) {
	const text = (value || '').trim();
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

	function handleSubmit(event) {
		event.preventDefault();
		setTouched({ from_email: true, message: true });
		const found = ['from_email', 'message']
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
			<article role="status" className="rounded-xl bg-bg-surface px-6 py-8">
				<h2 className="heading-h6-20-medium m-0 text-text-strong">Message sent</h2>
				<div className="my-6 border-b border-b-border" />
				<p className="body-body-16-regular m-0 text-text-strong">
					Thanks for contacting us. A curator replies to <span className="body-body-16-medium">{sentTo}</span>
					, usually within a few working days.
				</p>
				<div className="mt-6 flex flex-wrap gap-3">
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
			</article>
		);
	}

	return (
		<form noValidate onSubmit={handleSubmit}>
			{/* Locked while sending, so an edit cannot be lost when the sent message clears. */}
			<fieldset disabled={send.isPending} className="m-0 flex min-w-0 flex-col gap-8 border-0 p-0">
				<FieldGroup
					title="Send a message"
					description="Questions about Cinemata, a film, or your account. A curator replies by email."
				>
					{signedIn ? (
						<p className="body-body-14-regular m-0 text-text-muted">
							Sending as <span className="body-body-14-bold text-text-strong">{config.sender.name}</span>{' '}
							({config.sender.email}). We reply to this address.
						</p>
					) : (
						<>
							<TextField
								className="w-full"
								id="id_name"
								name="name"
								label="Your name (optional)"
								placeholder="Write here..."
								autoComplete="name"
								value={values.name}
								onChange={(event) => setValue('name', event.target.value)}
							/>
							<TextField
								className="w-full"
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
								onBlur={() => setTouched((current) => ({ ...current, from_email: true }))}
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
						rows={5}
						value={values.message}
						invalid={Boolean(errorFor('message'))}
						helperText={errorFor('message')}
						onChange={(event) => setValue('message', event.target.value)}
						onBlur={() => setTouched((current) => ({ ...current, message: true }))}
					/>
					{config.recaptchaSiteKey ? (
						<RecaptchaField
							siteKey={config.recaptchaSiteKey}
							widgetRef={recaptchaRef}
							onReadyChange={setRecaptchaReady}
						/>
					) : null}
				</FieldGroup>

				{problems.length ? (
					<div
						role="alert"
						className="body-body-14-regular rounded-xl bg-bg-danger-subtle px-5 py-4 text-text-danger"
					>
						<p className="body-body-14-bold m-0">Your message wasn’t sent. Fix these and try again:</p>
						<ul className="m-0 mt-2 pl-5">
							{problems.map((problem) => (
								<li key={problem}>{problem}</li>
							))}
						</ul>
					</div>
				) : null}

				<div className="flex flex-col-reverse gap-3 border-t border-border pt-6 sm:flex-row sm:justify-end">
					<Button type="submit" variant="primary" disabled={send.isPending || !recaptchaReady}>
						{send.isPending ? 'Sending…' : 'Send message'}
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
			<div className="add-media-feature @container/page mx-4 py-8 text-text sm:mx-6 lg:mx-10">
				<div className="mx-auto w-full max-w-[748px] min-w-0">
					<div className="flex flex-col gap-8">
						<div className="flex flex-col gap-3">
							<h1 className="heading-h4-32-medium m-0 text-text-strong">Contact us</h1>
							<p className="body-body-16-regular m-0 max-w-[720px] text-text-muted">
								Send a message to the Cinemata team. For trouble with your password, write to{' '}
								<a
									href="mailto:curators@cinemata.org"
									className="rounded-[2px] text-text-link no-underline hover:text-text-link-hover hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring-focus"
								>
									curators@cinemata.org
								</a>
								.
							</p>
						</div>
						<ContactForm config={pageConfig} />
					</div>
				</div>
			</div>
		</QueryClientProvider>
	);
}
