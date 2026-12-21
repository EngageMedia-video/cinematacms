import { QueryClientProvider } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { FieldGroup } from '../add-media/single-upload/components/FieldGroup';
import { Button, Dropdown, EditorField, Link, TextField } from '../shared/components';
import { CheckboxButton } from '../shared/components/CheckboxButton';
import { RadioButton } from '../shared/components/RadioButton';
import { NO_PHOTO, ProfilePhotoField } from './components/ProfilePhotoField';
import { SocialLinksField } from './components/SocialLinksField';
import { useSaveProfile } from './hooks/useSaveProfile';
import { readEditProfileConfig } from './pageConfig';
import editProfileQueryClient from './queryClient';
import { checkSocialLinks } from './socialLinks';

const FIELD_LABELS = {
	name: 'Name',
	description: 'Bionote',
	email: 'Email',
	location_country: 'Country',
	home_page: 'Website',
	logo: 'Profile photo or logo',
};

// Comment notifications live on the notification preferences page, so the profile keeps only privacy settings.
const SETTINGS = [
	['allow_contact', 'Contact form', 'Show a contact form on my public profile.'],
	['allow_mentions', 'Mentions', 'Let other members @mention me in comments.'],
	['disable_activity_logging', 'Pause activity history', 'Views, likes and watch history are not recorded.'],
];

const ROLES = [
	['advancedUser', 'Trusted user', 'Can add unlisted and restricted videos to playlists.'],
	['is_curator', 'Curator', 'Can view restricted videos and contact filmmakers for curatorial programs.'],
	['is_editor', 'Editor', 'Can edit and manage all media on the platform.'],
	['is_manager', 'Manager', 'Full administrative access, including users and settings.'],
];

function websiteError(value) {
	const text = value.trim();
	if (!text) return '';
	try {
		const url = new URL(/^[a-z][a-z0-9+.-]*:/i.test(text) ? text : `https://${text}`);
		if (url.protocol !== 'https:' && url.protocol !== 'http:') return 'Use a link that starts with https://';
		if (url.username || url.password) return 'Remove the sign-in details from this link.';
		return '';
	} catch {
		return 'Enter a full link, such as https://instagram.com/your-name';
	}
}

function fieldError(name, value) {
	const text = (value || '').trim();
	if (name === 'name' && !text) return 'Enter the name to show on your profile.';
	if (name === 'email' && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(text))
		return 'Enter an email address, such as name@example.org.';
	if (name === 'home_page') return websiteError(text);
	return '';
}

function serverProblems(fieldErrors) {
	return Object.entries(fieldErrors).flatMap(([field, messages]) =>
		// Social link errors already name the link: "<link>: <rule>".
		messages.map((message) =>
			field === 'social_media_links' || !FIELD_LABELS[field] ? message : `${FIELD_LABELS[field]}: ${message}`
		)
	);
}

function SettingCheckbox({ name, title, description, checked, onChange }) {
	return (
		<CheckboxButton
			name={name}
			checked={checked}
			onChange={onChange}
			className="items-start"
			controlClassName="mt-[2px]"
		>
			<span>
				<span className="body-body-16-regular block text-text-strong">{title}</span>
				<span className="body-body-12-regular block text-text-muted">{description}</span>
			</span>
		</CheckboxButton>
	);
}

function EditProfileForm({ config }) {
	const { values: initialValues, socialLinks, shareCard } = config;
	const [values, setValues] = useState({
		name: initialValues.name || '',
		description: initialValues.description || '',
		email: initialValues.email || '',
		location_country: initialValues.location_country || '',
		home_page: initialValues.home_page || '',
	});
	const [checks, setChecks] = useState(() => ({
		...Object.fromEntries(SETTINGS.map(([name]) => [name, Boolean(initialValues[name])])),
		...(initialValues.roles || {}),
	}));
	const [touched, setTouched] = useState({});
	const [serverErrors, setServerErrors] = useState({});
	const [rows, setRows] = useState(() =>
		socialLinks.rows.map((row, index) => ({
			id: index + 1,
			url: row.url,
			touched: true,
			legacy: Boolean(row.error),
		}))
	);
	const [nextRowId, setNextRowId] = useState(socialLinks.rows.length + 1);
	const [photo, setPhoto] = useState(NO_PHOTO);
	const [shareCardBackground, setShareCardBackground] = useState(shareCard.value);
	const [summary, setSummary] = useState(null);
	const [savedText, setSavedText] = useState('');
	const focusRowRef = useRef(null);
	const focusAddRef = useRef(false);
	const save = useSaveProfile(config.action);
	const linkChecks = checkSocialLinks(
		rows.map((row) => row.url),
		socialLinks.platforms
	);

	function clearResult() {
		setSummary(null);
		setSavedText('');
	}

	function setValue(name, value) {
		setValues((current) => ({ ...current, [name]: value }));
		setServerErrors((current) => ({ ...current, [name]: '' }));
		clearResult();
	}

	function errorFor(name) {
		return (touched[name] && fieldError(name, values[name])) || serverErrors[name] || '';
	}

	function updateRow(id, patch) {
		setRows((current) => current.map((row) => (row.id === id ? { ...row, ...patch } : row)));
		clearResult();
	}

	function addRow() {
		if (rows.length >= socialLinks.max) return;
		focusRowRef.current = nextRowId;
		setRows((current) => [...current, { id: nextRowId, url: '', touched: false, legacy: false }]);
		setNextRowId((id) => id + 1);
		clearResult();
	}

	function removeRow(id) {
		focusAddRef.current = true;
		setRows((current) => current.filter((row) => row.id !== id));
		clearResult();
	}

	function handleSubmit(event) {
		event.preventDefault();
		setTouched({ name: true, email: true, home_page: true });
		setRows((current) => current.map((row) => ({ ...row, touched: true })));
		const problems = ['name', 'email', 'home_page']
			.map((name) => [name, fieldError(name, values[name])])
			.filter(([, error]) => error)
			.map(([name, error]) => `${FIELD_LABELS[name]}: ${error}`);
		if (photo.error) problems.push(`${FIELD_LABELS.logo}: ${photo.error}`);
		linkChecks.forEach((check, index) => {
			if (check.error) problems.push(`${rows[index].url.trim()}: ${check.error}`);
		});
		if (problems.length) {
			setSummary(problems);
			setSavedText('');
			return;
		}

		const links = rows.map((row) => row.url.trim()).filter(Boolean);
		const body = new FormData();
		Object.entries(values).forEach(([name, value]) => body.set(name, value));
		body.set('social_media_links', links.join(', '));
		Object.entries(checks).forEach(([name, checked]) => checked && body.set(name, 'on'));
		if (photo.file) body.set('logo', photo.file);
		body.set('share_card_gradient', shareCardBackground);

		save.mutate(body, {
			onSuccess: () => {
				setRows((current) => current.filter((row) => row.url.trim()).map((row) => ({ ...row, legacy: false })));
				// The photo is saved: keep showing it, but do not send it again. A failed save keeps it for the retry.
				setPhoto((current) => ({ ...current, file: null, name: '' }));
				setServerErrors({});
				setSummary(null);
				setSavedText(
					`Profile updated. ${links.length} ${links.length === 1 ? 'social link shows' : 'social links show'} on your profile.`
				);
			},
			onError: (error) => {
				if (error.fieldErrors) {
					setServerErrors(
						Object.fromEntries(
							Object.entries(error.fieldErrors).map(([name, messages]) => [name, messages[0]])
						)
					);
					setSummary(serverProblems(error.fieldErrors));
				} else {
					setSummary(['The profile could not be saved. Check your connection and try again.']);
				}
			},
		});
	}

	const textField = (name, props) => (
		<TextField
			className="w-full"
			id={`id_${name}`}
			name={name}
			label={FIELD_LABELS[name]}
			placeholder="Write here..."
			value={values[name]}
			invalid={Boolean(errorFor(name))}
			helperText={errorFor(name)}
			onChange={(event) => setValue(name, event.target.value)}
			onBlur={() => setTouched((current) => ({ ...current, [name]: true }))}
			{...props}
		/>
	);

	return (
		<form noValidate onSubmit={handleSubmit}>
			{/* Locked while saving, so the result describes the values that were sent. */}
			<fieldset disabled={save.isPending} className="m-0 flex min-w-0 flex-col gap-8 border-0 p-0">
				<FieldGroup
					title="Profile"
					description="How you or your organisation appear on your profile and next to your media."
				>
					<ProfilePhotoField
						initial={(values.name.trim()[0] || '?').toUpperCase()}
						currentUrl={config.logo.url}
						maxBytes={config.logo.maxBytes}
						photo={photo}
						onChange={(next) => {
							setPhoto(next);
							clearResult();
						}}
					/>
					{textField('name', { required: true, autoComplete: 'name' })}
					<EditorField
						className="w-full"
						id="id_description"
						name="description"
						label={FIELD_LABELS.description}
						placeholder="Write here..."
						rows={5}
						value={values.description}
						onChange={(event) => setValue('description', event.target.value)}
					/>
				</FieldGroup>

				<FieldGroup
					title="Contact and location"
					description="Your email stays private. Cinemata uses it to reach you."
				>
					{textField('email', { type: 'email', required: true, autoComplete: 'email' })}
					<Dropdown
						className="w-full"
						id="id_location_country"
						name="location_country"
						label={FIELD_LABELS.location_country}
						options={config.countries}
						value={values.location_country}
						onChange={(next) => setValue('location_country', next)}
					/>
				</FieldGroup>

				<FieldGroup title="Links" description="Links show in the Details section of your profile.">
					{textField('home_page', { type: 'url', placeholder: 'https://your-site.org', autoComplete: 'url' })}
					{/* SOCIAL_MEDIA_LINKS_MAX=0 turns social links off, and UserForm drops the field. */}
					{socialLinks.max > 0 ? (
						<SocialLinksField
							rows={rows}
							checks={linkChecks}
							max={socialLinks.max}
							focusRowRef={focusRowRef}
							addRef={(element) => {
								if (element && focusAddRef.current && !element.disabled) {
									focusAddRef.current = false;
									element.focus();
								}
							}}
							onAdd={addRow}
							onRemove={removeRow}
							onChange={(id, url) => updateRow(id, { url, touched: false })}
							onBlur={(id) => updateRow(id, { touched: true })}
						/>
					) : null}
				</FieldGroup>

				<FieldGroup
					title="Share card"
					description="The background of the image people see when your profile link is posted on social media."
				>
					<div role="radiogroup" aria-label="Share card background" className="grid gap-4 sm:grid-cols-3">
						{shareCard.options.map((option) => (
							<RadioButton
								key={option.value}
								name="share_card_gradient"
								value={option.value}
								checked={shareCardBackground === option.value}
								onChange={() => {
									setShareCardBackground(option.value);
									clearResult();
								}}
								className="w-full rounded-ds-8 border border-border p-size-12 has-checked:border-border-active"
								controlClassName="peer-focus-visible:ring-2 peer-focus-visible:ring-ring-focus peer-focus-visible:ring-offset-2 peer-focus-visible:ring-offset-bg-surface"
							>
								<span className="flex items-center gap-3">
									{/* The gradient comes from the server, which draws the card with the same stops. */}
									<span
										aria-hidden="true"
										className="block h-[42px] w-[80px] rounded-ds-4"
										style={{ backgroundImage: option.background }}
									/>
									{option.label}
								</span>
							</RadioButton>
						))}
					</div>
				</FieldGroup>

				<FieldGroup title="Privacy">
					<div className="flex flex-col gap-5">
						{SETTINGS.map(([name, title, description]) => (
							<SettingCheckbox
								key={name}
								name={name}
								title={title}
								description={description}
								checked={checks[name]}
								onChange={() => {
									setChecks((current) => ({ ...current, [name]: !current[name] }));
									clearResult();
								}}
							/>
						))}
					</div>
				</FieldGroup>

				<FieldGroup title="Password" description="Change the password you use to sign in.">
					<div>
						<Link
							href={config.changePasswordUrl}
							variant="secondary-outline"
							className="rounded-ds-8 px-size-12 py-size-8 uppercase"
						>
							Change password
						</Link>
					</div>
				</FieldGroup>

				{initialValues.roles ? (
					<FieldGroup title="Roles" description="Only administrators see this section.">
						<div className="flex flex-col gap-5">
							{ROLES.map(([name, title, description]) => (
								<SettingCheckbox
									key={name}
									name={name}
									title={title}
									description={description}
									checked={Boolean(checks[name])}
									onChange={() => {
										setChecks((current) => ({ ...current, [name]: !current[name] }));
										clearResult();
									}}
								/>
							))}
						</div>
					</FieldGroup>
				) : null}

				{summary ? (
					<div
						role="alert"
						className="body-body-14-regular rounded-xl bg-bg-danger-subtle px-5 py-4 text-text-danger"
					>
						<p className="body-body-14-bold m-0">Your profile wasn’t updated. Fix these and try again:</p>
						<ul className="m-0 mt-2 pl-5">
							{summary.map((problem) => (
								<li key={problem}>{problem}</li>
							))}
						</ul>
					</div>
				) : null}
				{savedText ? (
					<div
						role="status"
						className="body-body-14-regular rounded-xl bg-bg-success-subtle px-5 py-4 text-text-success"
					>
						{savedText}
					</div>
				) : null}

				<div className="flex flex-col-reverse gap-3 border-t border-border pt-6 sm:flex-row sm:justify-end">
					<Link href={config.profileUrl} variant="secondary-outline" className="uppercase">
						Cancel
					</Link>
					<Button type="submit" variant="primary" disabled={save.isPending}>
						{save.isPending ? 'Updating…' : 'Update profile'}
					</Button>
				</div>
			</fieldset>
		</form>
	);
}

export function EditProfilePage({ config }) {
	const pageConfig = config ?? readEditProfileConfig();
	return (
		<QueryClientProvider client={editProfileQueryClient}>
			<div className="add-media-feature @container/page mx-4 py-8 text-text sm:mx-6 lg:mx-10">
				<div className="mx-auto w-full max-w-[748px] min-w-0">
					<div className="flex flex-col gap-8">
						<div className="flex flex-col gap-3">
							<h1 className="heading-h4-32-medium m-0 text-text-strong">Edit Profile</h1>
							<p className="body-body-16-regular m-0 max-w-[720px] text-text-muted">
								Update your photo, bionote, links and notification settings.
							</p>
						</div>
						<EditProfileForm config={pageConfig} />
					</div>
				</div>
			</div>
		</QueryClientProvider>
	);
}
