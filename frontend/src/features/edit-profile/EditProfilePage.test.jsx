import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EditProfilePage } from './EditProfilePage';

const PLATFORMS = [
	{
		id: 'instagram',
		name: 'Instagram',
		hosts: ['instagram.com'],
		handle_prefixes: [],
		prefix_required: false,
		at_handles: false,
		not_profiles: ['p'],
		numeric_posts: false,
		id_page: null,
		post_segments: [],
	},
];

function pageConfig(overrides = {}) {
	return {
		action: '/user/rivers/edit',
		profileUrl: '/user/rivers/',
		changePasswordUrl: '/accounts/password/change/',
		logo: { url: null, maxBytes: 2 * 1024 * 1024 },
		values: {
			name: 'Rivers Collective',
			description: '',
			email: 'rivers@example.org',
			location_country: 'KH',
			home_page: '',
			allow_contact: true,
			allow_mentions: true,
			disable_activity_logging: false,
			roles: null,
			...overrides.values,
		},
		countries: [
			{ value: 'XX', label: 'Not specified' },
			{ value: 'KH', label: 'Cambodia' },
		],
		socialLinks: {
			rows: [
				{ url: 'https://www.instagram.com/rivers.sample/', error: null },
				{
					url: 'https://www.instagram.com/',
					error: 'Link to your Instagram profile, not the Instagram home page.',
				},
			],
			max: 5,
			platforms: PLATFORMS,
			...overrides.socialLinks,
		},
		shareCard: {
			value: 'teal',
			options: [
				{
					value: 'teal',
					label: 'Teal',
					background: 'linear-gradient(10.49deg, #28979b 2.35%, #1a3f61 99.71%)',
				},
				{ value: 'blue', label: 'Blue', background: 'linear-gradient(10.49deg, #1a3f61 0.7%, #026690 100%)' },
				{
					value: 'sunset',
					label: 'Sunset',
					background: 'linear-gradient(10.49deg, #0f1a25 8.94%, #026690 48.83%, #ed7c30 96.7%)',
				},
			],
			...overrides.shareCard,
		},
	};
}

function respond(status, body) {
	return vi.fn(async () => ({ ok: status < 400, status, json: async () => body }));
}

describe('EditProfilePage', () => {
	beforeEach(() => {
		window.CinemataAnalytics = { trackEvents: vi.fn() };
	});

	afterEach(() => {
		vi.unstubAllGlobals();
		delete window.CinemataAnalytics;
	});

	it('groups the settings into the cards of the design', () => {
		render(<EditProfilePage config={pageConfig()} />);

		for (const title of ['Profile', 'Contact and location', 'Links', 'Privacy', 'Password']) {
			expect(screen.getByRole('heading', { name: title })).toBeInTheDocument();
		}
		expect(screen.queryByRole('heading', { name: 'Roles' })).toBeNull();
		expect(screen.getByRole('link', { name: 'Change password' })).toHaveAttribute(
			'href',
			'/accounts/password/change/'
		);
		expect(screen.getByRole('link', { name: 'Cancel' })).toHaveAttribute('href', '/user/rivers/');
	});

	it('leaves comment notifications to the notification preferences page', () => {
		render(<EditProfilePage config={pageConfig()} />);

		expect(screen.queryByRole('checkbox', { name: /Comment notifications/ })).toBeNull();
		expect(screen.getByRole('checkbox', { name: /Mentions/ })).toBeChecked();
		expect(screen.getByRole('checkbox', { name: /Contact form/ })).toBeChecked();
	});

	it('shows the roles to an administrator', () => {
		const roles = { advancedUser: false, is_curator: true, is_editor: false, is_manager: false };
		render(<EditProfilePage config={pageConfig({ values: { roles } })} />);

		expect(screen.getByRole('heading', { name: 'Roles' })).toBeInTheDocument();
		expect(screen.getByRole('checkbox', { name: /Curator/ })).toBeChecked();
	});

	it('shows how each saved link will appear and which one the profile hides', () => {
		render(<EditProfilePage config={pageConfig()} />);

		expect(screen.getByText('Instagram · shows as @rivers.sample')).toBeInTheDocument();
		expect(
			screen.getByText('Hidden from your profile. Link to your Instagram profile, not the Instagram home page.')
		).toBeInTheDocument();
		expect(
			screen.getByText(
				'1 saved link is hidden from your profile until you fix it. Change or remove it before you update your profile.'
			)
		).toBeInTheDocument();
	});

	it('asks for a name when the name is left empty', async () => {
		const user = userEvent.setup();
		render(<EditProfilePage config={pageConfig()} />);

		await user.clear(screen.getByRole('textbox', { name: /Name/ }));
		await user.tab();

		expect(screen.getByText('Enter the name to show on your profile.')).toBeInTheDocument();
	});

	it('lists every problem and sends nothing while a link breaks a rule', async () => {
		const fetch = respond(200, { success: true });
		vi.stubGlobal('fetch', fetch);
		const user = userEvent.setup();
		render(<EditProfilePage config={pageConfig()} />);

		await user.click(screen.getByRole('button', { name: 'Update profile' }));

		const alert = screen.getByRole('alert');
		expect(alert).toHaveTextContent('Your profile wasn’t updated. Fix these and try again:');
		expect(alert).toHaveTextContent(
			'https://www.instagram.com/: Link to your Instagram profile, not the Instagram home page.'
		);
		expect(fetch).not.toHaveBeenCalled();
	});

	it('saves the profile in the background and says how many links show', async () => {
		const fetch = respond(200, {
			success: true,
			url: '/user/rivers/',
			analytics_events: [{ name: 'profile_update' }],
		});
		vi.stubGlobal('fetch', fetch);
		const user = userEvent.setup();
		render(<EditProfilePage config={pageConfig()} />);

		await user.click(screen.getByRole('button', { name: 'Remove social media link 2' }));
		await user.click(screen.getByRole('button', { name: 'Update profile' }));

		expect(await screen.findByText('Profile updated. 1 social link shows on your profile.')).toBeInTheDocument();
		const [url, request] = fetch.mock.calls[0];
		expect(url).toBe('/user/rivers/edit');
		expect(request.headers['X-Requested-With']).toBe('XMLHttpRequest');
		expect(request.body.get('social_media_links')).toBe('https://www.instagram.com/rivers.sample/');
		expect(request.body.get('allow_contact')).toBe('on');
		expect(request.body.get('disable_activity_logging')).toBeNull();
		expect(request.body.has('notification_on_comments')).toBe(false);
		expect(window.CinemataAnalytics.trackEvents).toHaveBeenCalledWith([{ name: 'profile_update' }]);
	});

	it('sends the share card background the member picks', async () => {
		const fetch = respond(200, { success: true, url: '/user/rivers/', analytics_events: [] });
		vi.stubGlobal('fetch', fetch);
		const user = userEvent.setup();
		render(<EditProfilePage config={pageConfig({ socialLinks: { rows: [] } })} />);

		const backgrounds = screen.getByRole('radiogroup', { name: 'Share card background' });
		expect(within(backgrounds).getByRole('radio', { name: 'Teal' })).toBeChecked();
		await user.click(within(backgrounds).getByRole('radio', { name: 'Sunset' }));
		await user.click(screen.getByRole('button', { name: 'Update profile' }));

		await screen.findByText(/Profile updated/);
		expect(fetch.mock.calls[0][1].body.get('share_card_gradient')).toBe('sunset');
	});

	it('rings the share card background that has keyboard focus, like the privacy checkboxes', () => {
		render(<EditProfilePage config={pageConfig()} />);

		const control = screen.getByRole('radio', { name: 'Teal' }).nextElementSibling;
		expect(control).toHaveClass('peer-focus-visible:ring-2', 'peer-focus-visible:ring-ring-focus');
	});

	it('locks the form while the profile is saving', async () => {
		vi.stubGlobal(
			'fetch',
			vi.fn(() => new Promise(() => {}))
		);
		const user = userEvent.setup();
		render(<EditProfilePage config={pageConfig()} />);

		await user.click(screen.getByRole('button', { name: 'Remove social media link 2' }));
		await user.click(screen.getByRole('button', { name: 'Update profile' }));

		expect(screen.getByRole('textbox', { name: /Name/ })).toBeDisabled();
		expect(screen.getByRole('textbox', { name: 'Social media link 1' })).toBeDisabled();
	});

	it('lists the errors the server returns', async () => {
		vi.stubGlobal('fetch', respond(400, { success: false, errors: { email: ['Enter a valid email address.'] } }));
		const user = userEvent.setup();
		render(<EditProfilePage config={pageConfig()} />);

		await user.click(screen.getByRole('button', { name: 'Remove social media link 2' }));
		await user.click(screen.getByRole('button', { name: 'Update profile' }));

		expect(await screen.findByRole('alert')).toHaveTextContent('Email: Enter a valid email address.');
	});

	it('refuses a photo larger than 2 MB before it is uploaded', async () => {
		const user = userEvent.setup();
		render(<EditProfilePage config={pageConfig()} />);
		const photo = new File([new Uint8Array(2.5 * 1024 * 1024)], 'big.jpg', { type: 'image/jpeg' });

		await user.upload(screen.getByLabelText('Profile photo or logo'), photo);

		expect(screen.getByText('big.jpg is 2.5 MB. Choose an image up to 2 MB.')).toBeInTheDocument();
	});

	it('shows a saved photo without sending it again on the next update', async () => {
		const fetch = respond(200, { success: true, url: '/user/rivers/', analytics_events: [] });
		vi.stubGlobal('fetch', fetch);
		// jsdom has no object URLs.
		URL.createObjectURL = vi.fn(() => 'blob:new-photo');
		try {
			const user = userEvent.setup();
			const { container } = render(<EditProfilePage config={pageConfig({ socialLinks: { rows: [] } })} />);
			const photo = new File([new Uint8Array(1024)], 'new.jpg', { type: 'image/jpeg' });

			await user.upload(screen.getByLabelText('Profile photo or logo'), photo);
			await user.click(screen.getByRole('button', { name: 'Update profile' }));
			await screen.findByText(/Profile updated/);
			await user.click(screen.getByRole('button', { name: 'Update profile' }));

			await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
			expect(fetch.mock.calls[0][1].body.get('logo').name).toBe('new.jpg');
			expect(fetch.mock.calls[1][1].body.has('logo')).toBe(false);
			expect(screen.queryByText('new.jpg · saved when you update your profile')).toBeNull();
			expect(container.querySelector('img')).toHaveAttribute('src', 'blob:new-photo');
		} finally {
			delete URL.createObjectURL;
		}
	});

	it('lets the member clear a refused photo and keep the one they have', async () => {
		const fetch = respond(200, { success: true, url: '/user/rivers/', analytics_events: [] });
		vi.stubGlobal('fetch', fetch);
		const user = userEvent.setup();
		render(<EditProfilePage config={pageConfig({ socialLinks: { rows: [] } })} />);
		const photo = new File([new Uint8Array(2.5 * 1024 * 1024)], 'big.jpg', { type: 'image/jpeg' });

		await user.upload(screen.getByLabelText('Profile photo or logo'), photo);
		await user.click(screen.getByRole('button', { name: 'Clear' }));
		await user.click(screen.getByRole('button', { name: 'Update profile' }));

		expect(await screen.findByText(/Profile updated/)).toBeInTheDocument();
		expect(screen.queryByText(/big.jpg is 2.5 MB/)).toBeNull();
		expect(fetch.mock.calls[0][1].body.has('logo')).toBe(false);
	});

	it('drops a refused photo when the member closes the file picker without choosing', async () => {
		const user = userEvent.setup();
		render(<EditProfilePage config={pageConfig({ socialLinks: { rows: [] } })} />);
		const input = screen.getByLabelText('Profile photo or logo');
		const photo = new File([new Uint8Array(2.5 * 1024 * 1024)], 'big.jpg', { type: 'image/jpeg' });

		await user.upload(input, photo);
		fireEvent(input, new Event('cancel'));

		expect(screen.queryByText(/big.jpg is 2.5 MB/)).toBeNull();
	});

	it('leaves social links out when the site turns them off', () => {
		render(<EditProfilePage config={pageConfig({ socialLinks: { max: 0, rows: [] } })} />);

		expect(screen.queryByRole('group', { name: 'Social media links' })).toBeNull();
		expect(screen.getByRole('textbox', { name: 'Website' })).toBeInTheDocument();
	});

	it('stops adding links at the limit', () => {
		render(<EditProfilePage config={pageConfig({ socialLinks: { max: 2 } })} />);

		const links = screen.getByRole('group', { name: 'Social media links' });
		expect(within(links).getByRole('button', { name: '+ Add link' })).toBeDisabled();
		expect(within(links).getByText('You’ve added 2 links, the most a profile shows.')).toBeInTheDocument();
	});
});
