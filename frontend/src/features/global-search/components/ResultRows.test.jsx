import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { MemberResultRow } from './MemberResultRow';
import { PlaylistResultRow } from './PlaylistResultRow';
import { VideoResultRow } from './VideoResultRow';

describe('VideoResultRow', () => {
	it('links to the film and shows its title, author and running time', () => {
		render(
			<VideoResultRow item={{ title: 'River Song', author_name: 'Alice', duration: 125, url: '/view?m=abc' }} />
		);

		expect(screen.getByRole('link')).toHaveAttribute('href', '/view?m=abc');
		expect(screen.getByText('River Song')).toBeInTheDocument();
		expect(screen.getByText('Alice')).toBeInTheDocument();
		expect(screen.getByText('2:05')).toBeInTheDocument();
	});

	it('falls back to the film token, a placeholder title and a zero running time', () => {
		render(<VideoResultRow item={{ friendly_token: 'tok9', duration: 0 }} />);

		expect(screen.getByRole('link')).toHaveAttribute('href', '/view?m=tok9');
		expect(screen.getByText('Untitled')).toBeInTheDocument();
		expect(screen.getByText('0:00')).toBeInTheDocument();
	});

	it('shows no running time when the film has none', () => {
		render(<VideoResultRow item={{ title: 'Still', duration: null }} />);

		expect(screen.getByRole('link')).toHaveAttribute('href', '#');
		expect(screen.queryByText(/\d:\d\d/)).not.toBeInTheDocument();
	});
});

describe('PlaylistResultRow', () => {
	it('names the owner and how many videos the playlist holds', () => {
		render(<PlaylistResultRow item={{ title: 'Docs', user: 'alice', media_count: 3, url: '/playlists/p1' }} />);

		expect(screen.getByRole('link')).toHaveAttribute('href', '/playlists/p1');
		expect(screen.getByText('by alice . 3 videos')).toBeInTheDocument();
	});

	it('counts an empty playlist and names an untitled one', () => {
		render(<PlaylistResultRow item={{ media_count: 0 }} />);

		expect(screen.getByText('Untitled playlist')).toBeInTheDocument();
		expect(screen.getByText('0 videos')).toBeInTheDocument();
	});
});

describe('MemberResultRow', () => {
	it('shows the name, handle and location and links to the profile', () => {
		render(<MemberResultRow item={{ name: 'Bob Doc', username: 'bob', location: 'Manila' }} />);

		expect(screen.getByRole('link')).toHaveAttribute('href', '/user/bob');
		expect(screen.getByText('Bob Doc')).toBeInTheDocument();
		expect(screen.getByText('@bob . Manila')).toBeInTheDocument();
	});

	it('falls back to the handle as the name', () => {
		render(<MemberResultRow item={{ username: 'carol', url: '/user/carol/' }} />);

		expect(screen.getByRole('link')).toHaveAttribute('href', '/user/carol/');
		expect(screen.getByText('carol')).toBeInTheDocument();
	});
});

describe('selecting a result', () => {
	it('reports a plain left click and leaves modified or handled clicks to the browser', () => {
		const onSelect = vi.fn();
		// jsdom cannot navigate, so stop the link after React has seen the click.
		const stopNavigation = (event) => event.preventDefault();
		document.addEventListener('click', stopNavigation);
		try {
			render(<VideoResultRow item={{ title: 'Film', url: '/view?m=a' }} onSelect={onSelect} />);
			const link = screen.getByRole('link');

			for (const modifier of [
				{ ctrlKey: true },
				{ metaKey: true },
				{ shiftKey: true },
				{ altKey: true },
				{ button: 1 },
			]) {
				fireEvent.click(link, modifier);
			}
			expect(onSelect).not.toHaveBeenCalled();

			fireEvent.click(link);
			expect(onSelect).toHaveBeenCalledTimes(1);

			link.addEventListener('click', (event) => event.preventDefault());
			fireEvent.click(link);
			expect(onSelect).toHaveBeenCalledTimes(1);
		} finally {
			document.removeEventListener('click', stopNavigation);
		}
	});
});
