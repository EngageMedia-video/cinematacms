import PropTypes from 'prop-types';
import { useEffect, useState } from 'react';

import MediaPageStore from '../../../../static/js/pages/MediaPage/store.js';

import { PlaylistsSelection } from './media-save/PlaylistsSelection';
import { Button, Dialog, DialogClose, DialogContent, DialogTrigger, Icon, Text } from '../../../shared/components';
import { cn } from '../../../shared/utils/classNames.js';
import { usePausePlayerWhileOpen } from './usePausePlayerWhileOpen';

function isMediaInUserPlaylist() {
	const mediaId = MediaPageStore.get('media-id');
	const mediaData = MediaPageStore.get('media-data');
	const mediaIds = [mediaId, mediaData?.friendly_token].filter(Boolean);
	const playlists = MediaPageStore.get('playlists');

	if (!mediaIds.length || !Array.isArray(playlists)) {
		return false;
	}

	return playlists.some(
		(playlist) => Array.isArray(playlist.media_list) && playlist.media_list.some((item) => mediaIds.includes(item))
	);
}

function isMediaPrivate() {
	return MediaPageStore.get('media-data')?.state === 'private';
}

// The save-to-playlist dialog. Its children are the triggers that open it; the film
// page's empty PLAYLISTS card opens it with no trigger of its own.
export function SaveToPlaylistDialog({ children = null, open, onOpenChange }) {
	const [mediaIsPrivate, setMediaIsPrivate] = useState(isMediaPrivate);

	usePausePlayerWhileOpen(open);

	useEffect(() => {
		function syncPrivateState() {
			setMediaIsPrivate(isMediaPrivate());
		}

		MediaPageStore.on('loaded_media_data', syncPrivateState);

		return () => {
			MediaPageStore.removeListener('loaded_media_data', syncPrivateState);
		};
	}, []);

	return (
		<Dialog open={open} onOpenChange={onOpenChange}>
			{children}

			<DialogContent
				aria-label="Save to playlist"
				className="w-full max-w-110 rounded-ds-12 bg-bg-surface shadow-2xl"
			>
				{mediaIsPrivate ? (
					<div className="flex w-full flex-col gap-8 px-8 py-8">
						<div className="flex items-center justify-between">
							<Text as="h2" variant="h4-medium" className="text-text-strong m-0">
								Your film is private
							</Text>
							<DialogClose>
								<Button
									type="button"
									variant="icon"
									size="sm"
									aria-label="Close"
									icon={<Icon name="close" decorative />}
								/>
							</DialogClose>
						</div>
						<Text as="p" variant="body-14" className="text-text-muted m-0 p-0">
							Private films can't be added to a playlist. Update its visibility status to add it.
						</Text>
					</div>
				) : (
					<PlaylistsSelection triggerPopupClose={() => onOpenChange(false)} />
				)}
			</DialogContent>
		</Dialog>
	);
}

SaveToPlaylistDialog.propTypes = {
	children: PropTypes.node,
	open: PropTypes.bool.isRequired,
	onOpenChange: PropTypes.func.isRequired,
};

export function MediaSaveButton() {
	const [isOpen, setIsOpen] = useState(false);
	const [savedToPlaylist, setSavedToPlaylist] = useState(isMediaInUserPlaylist);

	const saveIconClassName = savedToPlaylist ? 'text-text-accent' : 'text-current';

	useEffect(() => {
		function syncSavedState() {
			setSavedToPlaylist(isMediaInUserPlaylist());
		}

		MediaPageStore.on('playlists_load', syncSavedState);
		MediaPageStore.on('media_playlist_addition_completed', syncSavedState);
		MediaPageStore.on('media_playlist_removal_completed', syncSavedState);

		return () => {
			MediaPageStore.removeListener('playlists_load', syncSavedState);
			MediaPageStore.removeListener('media_playlist_addition_completed', syncSavedState);
			MediaPageStore.removeListener('media_playlist_removal_completed', syncSavedState);
		};
	}, []);

	return (
		<SaveToPlaylistDialog open={isOpen} onOpenChange={setIsOpen}>
			<div className="sm:hidden">
				<DialogTrigger>
					<Button
						aria-label={savedToPlaylist ? 'Added to playlist' : 'Save to playlist'}
						variant="tertiary"
						icon={<Icon name="bookmarkFilled" className={saveIconClassName} />}
						className={cn(
							'body-body-14-medium whitespace-nowrap p-size-8',
							savedToPlaylist ? 'bg-bg-primary-hover' : undefined
						)}
						size="sm"
					/>
				</DialogTrigger>
			</div>
			<div className="hidden sm:block">
				<DialogTrigger>
					<Button
						aria-label={savedToPlaylist ? 'Added to playlist' : 'Save to playlist'}
						variant="tertiary"
						icon={<Icon name="bookmarkFilled" className={saveIconClassName} />}
						className={cn(
							'body-body-14-medium whitespace-nowrap',
							savedToPlaylist ? 'bg-bg-primary-hover' : undefined
						)}
						size="sm"
					>
						<Text as="span" variant="body-14-medium" className="whitespace-nowrap text-current">
							Save To Playlist
						</Text>
					</Button>
				</DialogTrigger>
			</div>
		</SaveToPlaylistDialog>
	);
}
