import { act, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { Notifications } from './Notifications';

const pageStoreMock = vi.hoisted(() => {
	const state = {
		notifications: [],
	};

	return {
		state,
		pageStore: {
			get: vi.fn((key) => {
				if (key === 'notifications-size') return state.notifications.length;
				if (key === 'notifications') {
					const nextNotifications = [...state.notifications];
					state.notifications = [];
					return nextNotifications;
				}
				return null;
			}),
			on: vi.fn(),
			removeListener: vi.fn(),
		},
		reset() {
			state.notifications = [];
			this.pageStore.get.mockClear();
			this.pageStore.on.mockClear();
			this.pageStore.removeListener.mockClear();
		},
	};
});

vi.mock('../../pages/_PageStore.js', () => ({
	default: pageStoreMock.pageStore,
}));

describe('Notifications', () => {
	beforeEach(() => {
		pageStoreMock.reset();
		document.body.innerHTML = '';
	});

	it('renders notifications in a body portal so they can sit above the app shell', async () => {
		pageStoreMock.state.notifications = [['notification-1', 'Media added to playlist']];
		const host = document.createElement('div');
		document.body.appendChild(host);

		render(<Notifications />, { container: host });

		await waitFor(() => {
			expect(screen.getByText('Media added to playlist')).toBeInTheDocument();
		});

		const notifications = document.body.querySelector('.notifications');
		expect(notifications).toBeInTheDocument();
		expect(host.querySelector('.notifications')).not.toBeInTheDocument();
	});

	it('shows a new notification after an earlier one has hidden', async () => {
		// A fresh module, so no notification from another test is still counted as visible.
		vi.resetModules();
		const { Notifications: FreshNotifications } = await import('./Notifications');
		vi.useFakeTimers();
		try {
			render(<FreshNotifications />);
			const onNotificationAdded = pageStoreMock.pageStore.on.mock.calls.find(
				([eventName]) => eventName === 'added_notification'
			)[1];

			pageStoreMock.state.notifications = [['first', 'Impact submitted for review.']];
			act(() => onNotificationAdded());
			expect(screen.getByText('Impact submitted for review.')).toBeInTheDocument();

			// Each notification hides after five seconds and leaves the DOM a second later.
			act(() => vi.advanceTimersByTime(6000));
			expect(screen.queryByText('Impact submitted for review.')).not.toBeInTheDocument();

			pageStoreMock.state.notifications = [['second', 'Changes saved.']];
			act(() => onNotificationAdded());
			expect(screen.getByText('Changes saved.')).toBeInTheDocument();

			act(() => vi.advanceTimersByTime(6000));
			pageStoreMock.state.notifications = [['third', 'Impact deleted.']];
			act(() => onNotificationAdded());
			expect(screen.getByText('Impact deleted.')).toBeInTheDocument();
		} finally {
			vi.useRealTimers();
		}
	});
});
