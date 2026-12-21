import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ProfileHeader } from './ProfileHeader';

const AUTHOR = { username: 'rivers', name: 'Rivers Collective', date_added: '2026-11-01T00:00:00Z' };

describe('ProfileHeader', () => {
	beforeEach(() => {
		// UserRoleBadge reads the hover capability of the pointer.
		window.matchMedia = vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
	});

	afterEach(() => {
		delete window.matchMedia;
	});

	it('counts one video in the singular', () => {
		render(<ProfileHeader author={{ ...AUTHOR, media_count: 1 }} />);

		expect(screen.getByText('1 video')).toBeInTheDocument();
	});

	it('counts several videos in the plural', () => {
		render(<ProfileHeader author={{ ...AUTHOR, media_count: 1200 }} />);

		expect(screen.getByText('1,200 videos')).toBeInTheDocument();
	});
});
