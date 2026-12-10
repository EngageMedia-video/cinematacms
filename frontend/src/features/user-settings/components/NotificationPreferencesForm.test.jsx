import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { NotificationPreferencesForm } from './NotificationPreferencesForm';

// The preferences API's answer for a member who has saved nothing, trimmed to three categories.
const PAGE = {
	delivery_channels: [
		{ key: 'in_app', label: 'App' },
		{ key: 'email', label: 'Email' },
	],
	categories: [
		{
			key: 'comments',
			label: 'Comments',
			types: [
				{
					key: 'comment',
					label: 'New comment on your media',
					user_can_disable: true,
					channels: ['in_app', 'email'],
				},
				{ key: 'mention', label: 'You were mentioned in a comment', user_can_disable: true, channels: [] },
			],
		},
		{
			key: 'activity',
			label: 'Activity',
			types: [{ key: 'like', label: 'Someone liked your media', user_can_disable: true, channels: ['in_app'] }],
		},
		{
			key: 'staff',
			label: 'Staff',
			types: [
				{
					key: 'media_reported',
					label: 'Media was reported',
					user_can_disable: false,
					channels: ['in_app', 'email'],
				},
			],
		},
	],
};

const hookMocks = vi.hoisted(() => ({
	mutate: vi.fn(),
	reset: vi.fn(),
	queryState: {},
	mutationState: {},
}));

vi.mock('../hooks/useNotificationPreferences', () => ({
	useNotificationPreferences: () => hookMocks.queryState,
}));

vi.mock('../hooks/useUpdateNotificationPreferences', () => ({
	useUpdateNotificationPreferences: () => ({
		mutate: hookMocks.mutate,
		reset: hookMocks.reset,
		...hookMocks.mutationState,
	}),
}));

// The API's answer after the given type's delivery channels changed on the server.
function pageWith(typeKey, channels) {
	return {
		...PAGE,
		categories: PAGE.categories.map((category) => ({
			...category,
			types: category.types.map((type) => (type.key === typeKey ? { ...type, channels } : type)),
		})),
	};
}

function box(channel, type) {
	return screen.getByRole('checkbox', { name: `${channel} for ${type}` });
}

function renderForm() {
	return render(<NotificationPreferencesForm />);
}

describe('NotificationPreferencesForm', () => {
	beforeEach(() => {
		hookMocks.mutate.mockReset();
		hookMocks.reset.mockReset();
		hookMocks.queryState = { data: PAGE, isLoading: false, isError: false, error: null };
		hookMocks.mutationState = { isPending: false, isSuccess: false, isError: false, error: null };
	});

	it('lists every type from the API once, under its category, in API order', () => {
		renderForm();

		const comments = within(screen.getByRole('group', { name: 'Comments' }));
		const first = comments.getByText('New comment on your media');
		const second = comments.getByText('You were mentioned in a comment');
		expect(first.compareDocumentPosition(second)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
		expect(
			within(screen.getByRole('group', { name: 'Activity' })).getByText('Someone liked your media')
		).toBeInTheDocument();
		expect(
			within(screen.getByRole('group', { name: 'Staff' })).getByText('Media was reported')
		).toBeInTheDocument();
		expect(screen.getAllByRole('checkbox')).toHaveLength(8);
	});

	it('shows a type added to the API with no change to the page', () => {
		hookMocks.queryState.data = {
			...PAGE,
			categories: [
				...PAGE.categories,
				{
					key: 'films',
					label: 'Your films',
					types: [
						{ key: 'subtitles_ready', label: 'Subtitles are ready', user_can_disable: true, channels: [] },
					],
				},
			],
		};
		renderForm();

		expect(
			within(screen.getByRole('group', { name: 'Your films' })).getByText('Subtitles are ready')
		).toBeInTheDocument();
		expect(box('App', 'Subtitles are ready')).not.toBeChecked();
	});

	it('shows each group subheading once, above its first type, and each description under its label', () => {
		const impactType = (key, label, group, description) => ({
			key,
			label,
			description,
			group,
			user_can_disable: true,
			channels: ['in_app'],
		});
		hookMocks.queryState.data = {
			...PAGE,
			categories: [
				{
					key: 'community_impact',
					label: 'Community Impact',
					types: [
						impactType('impact_on_film', 'Impact added to your film', 'Your film', 'On your film.'),
						impactType('impact_film_change', 'Changes to impact on your film', 'Your film', 'Edits.'),
						impactType('impact_thanked', 'Thanks for impact you added', 'Impact story you added', ''),
					],
				},
			],
		};
		renderForm();

		const impact = within(screen.getByRole('group', { name: 'Community Impact' }));
		expect(impact.getAllByText('Your film')).toHaveLength(1);
		expect(
			impact.getByText('Your film').compareDocumentPosition(impact.getByText('Impact added to your film'))
		).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
		expect(
			impact
				.getByText('Changes to impact on your film')
				.compareDocumentPosition(impact.getByText('Impact story you added'))
		).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
		expect(box('App', 'Impact added to your film')).toHaveAccessibleDescription('On your film.');
		expect(box('Email', 'Impact added to your film')).toHaveAccessibleDescription('On your film.');
		expect(box('App', 'Thanks for impact you added')).not.toHaveAttribute('aria-describedby');
	});

	it('ticks each delivery channel the API returns', () => {
		renderForm();

		expect(box('App', 'New comment on your media')).toBeChecked();
		expect(box('Email', 'New comment on your media')).toBeChecked();
		expect(box('App', 'Someone liked your media')).toBeChecked();
		expect(box('Email', 'Someone liked your media')).not.toBeChecked();
	});

	it('lets every delivery channel of a type that is off be ticked', () => {
		renderForm();

		for (const channel of ['App', 'Email']) {
			expect(box(channel, 'You were mentioned in a comment')).not.toBeChecked();
			expect(box(channel, 'You were mentioned in a comment')).toBeEnabled();
		}
	});

	it('shows every delivery channel of a type that cannot be disabled as always on', () => {
		renderForm();

		for (const channel of ['App', 'Email']) {
			expect(box(channel, 'Media was reported')).toBeChecked();
			expect(box(channel, 'Media was reported')).toBeDisabled();
		}
		expect(screen.getByText('App and Email are always on')).toBeInTheDocument();
	});

	it('saves only the types that changed, as delivery channel lists', async () => {
		const user = userEvent.setup();
		renderForm();

		await user.click(box('App', 'New comment on your media'));
		await user.click(box('Email', 'Someone liked your media'));
		await user.click(box('App', 'You were mentioned in a comment'));
		expect(screen.getByRole('status')).toHaveTextContent('3 unsaved changes');
		await user.click(screen.getByRole('button', { name: 'Save changes' }));

		expect(hookMocks.mutate).toHaveBeenCalledTimes(1);
		expect(hookMocks.mutate.mock.calls[0][0]).toEqual({
			channels_by_type: { comment: ['email'], like: ['in_app', 'email'], mention: ['in_app'] },
		});
	});

	it('each delivery channel turns on and off on its own', async () => {
		const user = userEvent.setup();
		renderForm();

		await user.click(box('App', 'New comment on your media'));
		expect(box('App', 'New comment on your media')).not.toBeChecked();
		expect(box('Email', 'New comment on your media')).toBeChecked();
		expect(box('Email', 'New comment on your media')).toBeEnabled();

		await user.click(box('App', 'New comment on your media'));
		expect(box('App', 'New comment on your media')).toBeChecked();
		expect(screen.queryByRole('button', { name: 'Save changes' })).not.toBeInTheDocument();
	});

	it('saves a type with every delivery channel unticked as off, and email alone as email only', async () => {
		const user = userEvent.setup();
		renderForm();

		await user.click(box('App', 'New comment on your media'));
		await user.click(box('Email', 'New comment on your media'));
		await user.click(box('Email', 'You were mentioned in a comment'));
		await user.click(screen.getByRole('button', { name: 'Save changes' }));

		expect(hookMocks.mutate.mock.calls[0][0]).toEqual({ channels_by_type: { comment: [], mention: ['email'] } });
	});

	it('a box changed and changed back follows the server when the preferences are fetched again', async () => {
		const user = userEvent.setup();
		const { rerender } = renderForm();

		await user.click(box('Email', 'New comment on your media'));
		await user.click(box('Email', 'New comment on your media'));
		hookMocks.queryState.data = pageWith('comment', ['in_app']);
		rerender(<NotificationPreferencesForm />);

		expect(box('Email', 'New comment on your media')).not.toBeChecked();
		expect(screen.queryByRole('status')).not.toBeInTheDocument();
	});

	it('ticking App on a type that was off saves it as in-app only', async () => {
		const user = userEvent.setup();
		renderForm();

		await user.click(box('App', 'You were mentioned in a comment'));
		await user.click(screen.getByRole('button', { name: 'Save changes' }));

		expect(hookMocks.mutate.mock.calls[0][0]).toEqual({ channels_by_type: { mention: ['in_app'] } });
	});

	it('Reset puts back the saved choice', async () => {
		const user = userEvent.setup();
		renderForm();

		await user.click(box('Email', 'New comment on your media'));
		expect(screen.getByRole('status')).toHaveTextContent('1 unsaved change');
		await user.click(screen.getByRole('button', { name: 'Reset' }));

		expect(box('Email', 'New comment on your media')).toBeChecked();
		expect(screen.queryByRole('status')).not.toBeInTheDocument();
	});

	it('clears the draft once the save succeeds, so the page shows what the server saved', async () => {
		// The update hook puts the server's answer in the query cache before calling onSuccess.
		hookMocks.mutate.mockImplementation((_patch, options) => {
			hookMocks.queryState.data = pageWith('comment', ['in_app']);
			hookMocks.mutationState.isSuccess = true;
			options.onSuccess();
		});
		const user = userEvent.setup();
		const { rerender } = renderForm();

		await user.click(box('Email', 'New comment on your media'));
		await user.click(screen.getByRole('button', { name: 'Save changes' }));
		rerender(<NotificationPreferencesForm />);

		expect(box('Email', 'New comment on your media')).not.toBeChecked();
		expect(screen.getByRole('status')).toHaveTextContent('Saved');

		// A later change on the server shows, because no draft is left over.
		hookMocks.queryState.data = pageWith('comment', ['in_app', 'email']);
		rerender(<NotificationPreferencesForm />);

		expect(box('Email', 'New comment on your media')).toBeChecked();
	});

	it('shows a save error', () => {
		hookMocks.mutationState.isError = true;
		hookMocks.mutationState.error = new Error('Failed to update preferences (400): Unknown notification type.');
		renderForm();

		expect(screen.getByRole('alert')).toHaveTextContent('Unknown notification type.');
	});

	it('shows a load error', () => {
		hookMocks.queryState = { data: undefined, isLoading: false, isError: true, error: new Error('boom') };
		renderForm();

		expect(screen.getByText('Failed to load preferences: boom')).toBeInTheDocument();
	});
});
