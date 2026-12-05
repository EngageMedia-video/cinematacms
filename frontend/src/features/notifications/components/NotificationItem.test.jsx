import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { NotificationItem } from './NotificationItem';

vi.mock('../hooks/useMarkAsRead', () => ({
	useMarkAsRead: () => ({ mutateAsync: vi.fn().mockResolvedValue({}) }),
}));

const CREATED_AT = '2026-12-02T08:00:00Z';

function impactNotification(overrides = {}) {
	return {
		id: 1,
		notification_type: 'impact_reviewed',
		message: 'Your impact story on Monsoon Diary has been approved by a moderator. It is now published.',
		action_url: '/view?m=abc&tab=impact',
		is_read: false,
		actor: null,
		created_at: CREATED_AT,
		metadata: {
			event: 'approved',
			impact_category: 'award',
			sender: 'cinemata',
			emphasis: ['Monsoon Diary'],
		},
		...overrides,
	};
}

function boldTexts(container) {
	return Array.from(container.querySelectorAll('.font-bold')).map((node) => node.textContent);
}

describe('NotificationItem', () => {
	it('shows the Cinemata emblem and the impact category for a moderation result', () => {
		const { container } = render(<NotificationItem notification={impactNotification()} />);

		expect(screen.getByTestId('cinemata-avatar')).toBeInTheDocument();
		expect(screen.getByTestId('impact-category-badge')).toContainElement(
			container.querySelector('[data-icon="impactCertificate"]')
		);
		expect(boldTexts(container)).toEqual(['Monsoon Diary']);
		expect(screen.getByRole('button')).toHaveTextContent(
			'Your impact story on Monsoon Diary has been approved by a moderator. It is now published.'
		);
	});

	it('shows the person and bolds every name in a card they sent', () => {
		const notification = impactNotification({
			notification_type: 'impact_moderation',
			message: 'Dewi Lestari added a new impact story to Monsoon Diary. It’s ready for your review.',
			actor: {
				username: 'dewi',
				name: 'Dewi Lestari',
				thumbnail_url: 'https://example.test/dewi.jpg',
				url: '/user/dewi',
			},
			metadata: {
				event: 'submitted',
				impact_category: 'screening',
				sender: 'actor',
				emphasis: ['Dewi Lestari', 'Monsoon Diary'],
			},
		});

		const { container } = render(<NotificationItem notification={notification} />);

		expect(screen.queryByTestId('cinemata-avatar')).not.toBeInTheDocument();
		expect(container.querySelector('img[src="https://example.test/dewi.jpg"]')).toBeInTheDocument();
		expect(container.querySelector('[data-icon="impactFilmReel"]')).toBeInTheDocument();
		expect(boldTexts(container)).toEqual(['Dewi Lestari', 'Monsoon Diary']);
	});

	it('shows the film owner and the impact category on a thanks card', () => {
		const notification = impactNotification({
			notification_type: 'impact_thanked',
			message: 'Film Owner appreciated your impact story on Monsoon Diary. Thanks for your help!',
			actor: {
				username: 'owner',
				name: 'Film Owner',
				thumbnail_url: 'https://example.test/owner.jpg',
				url: '/user/owner',
			},
			metadata: {
				event: 'thanked',
				impact_category: 'award',
				sender: 'actor',
				emphasis: ['Film Owner', 'Monsoon Diary'],
			},
		});

		const { container } = render(<NotificationItem notification={notification} />);

		expect(container.querySelector('img[src="https://example.test/owner.jpg"]')).toBeInTheDocument();
		expect(screen.getByTestId('impact-category-badge')).toContainElement(
			container.querySelector('[data-icon="impactCertificate"]')
		);
		expect(boldTexts(container)).toEqual(['Film Owner', 'Monsoon Diary']);
	});

	it('treats a name with pattern characters as plain text', () => {
		const notification = impactNotification({
			message: 'Your impact story on Who? (Part 1) wasn’t approved.',
			metadata: { sender: 'cinemata', impact_category: 'article', emphasis: ['Who? (Part 1)'] },
		});

		const { container } = render(<NotificationItem notification={notification} />);

		expect(boldTexts(container)).toEqual(['Who? (Part 1)']);
	});

	it('keeps the type badge and bold actor name on other notifications', () => {
		const { container } = render(
			<NotificationItem
				notification={{
					id: 2,
					notification_type: 'comment',
					message: "naufal commented on 'Monsoon Diary'",
					action_url: '/view?m=abc',
					is_read: true,
					actor: { username: 'naufal', name: 'Naufal', thumbnail_url: null, url: '/user/naufal' },
					created_at: CREATED_AT,
					metadata: {},
				}}
			/>
		);

		expect(screen.queryByTestId('impact-category-badge')).not.toBeInTheDocument();
		expect(container.querySelector('[data-icon="commentBlue"]')).toBeInTheDocument();
		expect(boldTexts(container)).toEqual(['naufal']);
	});
});
