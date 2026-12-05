import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { NotificationPreferencesForm } from './NotificationPreferencesForm';

const hookMocks = vi.hoisted(() => {
	const defaultPreferences = {
		on_comment: 'email',
		on_like: 'in_app',
		on_added_to_playlist: 'in_app',
		on_follow: 'email',
		on_mention: 'email',
		on_new_media_from_following: 'email',
		on_reply: 'email',
		on_impact_added_to_film: 'in_app',
		on_impact_changed_on_film: 'in_app',
		on_impact_reviewed: 'in_app',
		on_impact_deleted: 'in_app',
		on_impact_thanked: 'in_app',
		is_admin: false,
	};

	return {
		defaultPreferences,
		mutate: vi.fn(),
		reset: vi.fn(),
		queryState: {
			data: defaultPreferences,
			isLoading: false,
			isError: false,
			error: null,
		},
		mutationState: {
			isPending: false,
			isSuccess: false,
			isError: false,
			error: null,
		},
		resetMocks() {
			this.mutate.mockReset();
			this.reset.mockReset();
			this.queryState.data = { ...defaultPreferences };
			this.queryState.isLoading = false;
			this.queryState.isError = false;
			this.queryState.error = null;
			this.mutationState.isPending = false;
			this.mutationState.isSuccess = false;
			this.mutationState.isError = false;
			this.mutationState.error = null;
		},
	};
});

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

function renderForm() {
	return render(<NotificationPreferencesForm />);
}

function channelGroup(label) {
	return screen.getByRole('group', { name: `${label} notification channel` });
}

describe('NotificationPreferencesForm', () => {
	beforeEach(() => {
		hookMocks.resetMocks();
	});

	it('lists the working rows under Engagement & Discussions, with Replies last as coming soon', () => {
		renderForm();

		const section = within(screen.getByRole('group', { name: 'Engagement & Discussions' }));
		const rowLabels = [
			'New comment on your film',
			'New reactions to your film',
			'When someone mentions you',
			'Your film is added to a playlist',
			'Replies to your comment',
		].map((label) => section.getByText(label));
		for (let i = 1; i < rowLabels.length; i += 1) {
			expect(rowLabels[i - 1].compareDocumentPosition(rowLabels[i])).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
		}

		expect(section.getAllByText('Coming soon')).toHaveLength(1);
		expect(
			screen.queryByRole('group', { name: 'Replies to your comment notification channel' })
		).not.toBeInTheDocument();
	});

	it('explains the App and Email channels and names the emails that are always sent', () => {
		renderForm();

		expect(screen.getByRole('heading', { level: 2, name: 'Notification Preferences' })).toBeInTheDocument();
		expect(
			screen.getByText(
				'Choose how you hear about activity on your films and in discussions. App shows it in your Cinemata notifications. Email sends it to your inbox as well.'
			)
		).toBeInTheDocument();
		expect(
			screen.getByText(
				'Some updates are always sent by email, such as when your film is published or its visibility window ends.'
			)
		).toBeInTheDocument();
	});

	it('removes the sections and rows that have no notification behind them', () => {
		renderForm();

		for (const label of [
			'Upload & Archive Updates',
			'Institutional / Access Notifications',
			'Upload completed',
			'Upload failed',
			'Processing completed',
			'Scheduled visibility change',
			'New films from filmmakers you follow',
			'Film accessed by reviewer',
			'Request for screening or usage',
			'Film added to a curated collection',
		]) {
			expect(screen.queryByText(label)).not.toBeInTheDocument();
		}
	});

	it('hides unavailable security and platform announcement groups', () => {
		renderForm();

		expect(screen.queryByText('Security & Privacy Alerts')).not.toBeInTheDocument();
		expect(screen.queryByText('Platform announcements')).not.toBeInTheDocument();
		expect(screen.queryByText('Account login from new device')).not.toBeInTheDocument();
	});

	it('only exposes Comments, Likes, Mentions, and Added to playlist as editable engagement rows', () => {
		renderForm();

		const section = within(screen.getByRole('group', { name: 'Engagement & Discussions' }));
		expect(section.getAllByRole('group', { name: /notification channel/i })).toHaveLength(4);
		expect(channelGroup('New comment on your film')).toBeInTheDocument();
		expect(channelGroup('New reactions to your film')).toBeInTheDocument();
		expect(channelGroup('When someone mentions you')).toBeInTheDocument();
		expect(channelGroup('Your film is added to a playlist')).toBeInTheDocument();
		expect(screen.queryByRole('switch')).not.toBeInTheDocument();
		expect(screen.queryByText('Push notification')).not.toBeInTheDocument();
		expect(screen.queryByText('Email Notification')).not.toBeInTheDocument();
	});

	it('uses compact channel labels with full accessible names', () => {
		renderForm();

		for (const label of [
			'New comment on your film',
			'New reactions to your film',
			'Your film is added to a playlist',
		]) {
			const group = within(channelGroup(label));

			expect(group.getAllByRole('button').map((button) => button.textContent)).toEqual(['Off', 'App', 'Email']);
			expect(group.getByRole('button', { name: 'In-App' })).toBeInTheDocument();
			expect(group.getByRole('button', { name: 'In-App + Email' })).toBeInTheDocument();
		}
	});

	it('does not mutate other editable rows when one row changes', async () => {
		const user = userEvent.setup();
		renderForm();

		await user.click(within(channelGroup('New comment on your film')).getByRole('button', { name: 'Off' }));

		expect(within(channelGroup('New comment on your film')).getByRole('button', { name: 'Off' })).toHaveAttribute(
			'aria-pressed',
			'true'
		);
		expect(
			within(channelGroup('New reactions to your film')).getByRole('button', { name: 'In-App' })
		).toHaveAttribute('aria-pressed', 'true');
		expect(
			within(channelGroup('Your film is added to a playlist')).getByRole('button', { name: 'In-App' })
		).toHaveAttribute('aria-pressed', 'true');
	});

	it('saves only changed editable preference keys', async () => {
		const user = userEvent.setup();
		renderForm();

		await user.click(within(channelGroup('New comment on your film')).getByRole('button', { name: 'Off' }));
		await user.click(
			within(channelGroup('Your film is added to a playlist')).getByRole('button', {
				name: 'In-App + Email',
			})
		);
		await user.click(screen.getByRole('button', { name: 'Save changes' }));

		expect(hookMocks.mutate).toHaveBeenCalledTimes(1);
		expect(hookMocks.mutate).toHaveBeenCalledWith({
			on_comment: 'none',
			on_added_to_playlist: 'email',
		});
	});

	it('shows the saved mention channel and saves a change to it', async () => {
		hookMocks.queryState.data = { ...hookMocks.defaultPreferences, on_mention: 'email' };
		const user = userEvent.setup();
		renderForm();

		const mentions = within(channelGroup('When someone mentions you'));
		expect(mentions.getByRole('button', { name: 'In-App + Email' })).toHaveAttribute('aria-pressed', 'true');

		await user.click(mentions.getByRole('button', { name: 'Off' }));
		await user.click(screen.getByRole('button', { name: 'Save changes' }));

		expect(hookMocks.mutate).toHaveBeenCalledWith({ on_mention: 'none' });
	});

	describe('Community Impact', () => {
		function impactSection() {
			return within(screen.getByRole('group', { name: 'Community Impact' }));
		}

		function channelLabels(container) {
			return container
				.getAllByRole('group', { name: /notification channel/i })
				.map((group) => group.getAttribute('aria-label'));
		}

		it('shows a film owner and contributor both groups of rows with their descriptions', () => {
			renderForm();

			const yourFilm = within(impactSection().getByRole('group', { name: 'Your film' }));
			expect(channelLabels(yourFilm)).toEqual([
				'Impact added to your film notification channel',
				'Changes to impact on your film notification channel',
			]);
			expect(
				yourFilm.getByText('Live or waiting for review, and when someone else\u2019s entry is approved.')
			).toBeInTheDocument();
			expect(yourFilm.getByText('When a Moderator or Curator edits an entry on your film.')).toBeInTheDocument();

			const youAdded = within(impactSection().getByRole('group', { name: 'Impact story you added' }));
			expect(channelLabels(youAdded)).toEqual([
				'Impact you added was reviewed notification channel',
				'Impact you added was deleted notification channel',
				'Thanks for impact you added notification channel',
			]);
			expect(
				youAdded.getByText('When a moderator deleted an impact that was previously approved')
			).toBeInTheDocument();
			expect(youAdded.getByText('When a filmmaker thanks you for adding impact.')).toBeInTheDocument();
			expect(youAdded.queryByText('Coming soon')).not.toBeInTheDocument();
		});

		it('shows an admin only the rows about impact they added', () => {
			hookMocks.queryState.data = { ...hookMocks.defaultPreferences, is_admin: true };
			renderForm();

			expect(impactSection().queryByRole('group', { name: 'Your film' })).not.toBeInTheDocument();
			const youAdded = within(impactSection().getByRole('group', { name: 'Impact story you added' }));
			expect(channelLabels(youAdded)).toEqual([
				'Impact you added was reviewed notification channel',
				'Thanks for impact you added notification channel',
			]);
			expect(youAdded.queryByText('Impact you added was deleted')).not.toBeInTheDocument();
		});

		it('shows the saved impact channels and saves a change to one', async () => {
			hookMocks.queryState.data = { ...hookMocks.defaultPreferences, on_impact_deleted: 'email' };
			const user = userEvent.setup();
			renderForm();

			expect(
				within(channelGroup('Impact you added was deleted')).getByRole('button', { name: 'In-App + Email' })
			).toHaveAttribute('aria-pressed', 'true');

			await user.click(
				within(channelGroup('Impact you added was reviewed')).getByRole('button', { name: 'Off' })
			);
			await user.click(screen.getByRole('button', { name: 'Save changes' }));

			expect(hookMocks.mutate).toHaveBeenCalledWith({ on_impact_reviewed: 'none' });
		});

		it('saves a change to the thanks channel', async () => {
			const user = userEvent.setup();
			renderForm();

			await user.click(
				within(channelGroup('Thanks for impact you added')).getByRole('button', { name: 'In-App + Email' })
			);
			await user.click(screen.getByRole('button', { name: 'Save changes' }));

			expect(hookMocks.mutate).toHaveBeenCalledWith({ on_impact_thanked: 'email' });
		});
	});
});
