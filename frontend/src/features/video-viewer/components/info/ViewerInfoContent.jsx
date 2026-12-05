import React, { useContext, useState, useEffect, useId, useLayoutEffect, useRef } from 'react';
import UserContext, { UserConsumer } from '../../../../static/js/contexts/UserContext';
import SiteContext from '../../../../static/js/contexts/SiteContext';
import PlaylistsContext from '../../../../static/js/contexts/PlaylistsContext';
import PageStore from '../../../../static/js/pages/_PageStore';
import * as PageActions from '../../../../static/js/pages/_PageActions';
import MediaPageStore from '../../../../static/js/pages/MediaPage/store.js';
import * as MediaPageActions from '../../../../static/js/pages/MediaPage/actions.js';
import { formatInnerLink } from '../../../../static/js/functions/formatInnerLink';
import { LinkifiedText } from '../../../shared/components/LinkifiedText';
import { TabContent, TabView } from '../../../shared/components/TabView/TabView.jsx';
import { Text } from '../../../shared/components/Text/Text.jsx';
import { SaveToPlaylistDialog } from '../actions/MediaSaveButton';
import { CommunityImpactSection } from '../community-impact';
import { MediaAuthorBanner } from './MediaAuthorBanner.jsx';
import { MediaMetaField } from './MediaMetaField.jsx';
import { Link } from '../../../shared/components/Link/Link.jsx';
import { Button } from '../../../shared/components/Button/Button.jsx';
import { Dialog, DialogClose, DialogTrigger } from '../../../shared/components/Dialog/Dialog.jsx';
import { ConfirmationDialogContent } from '../../../shared/components/ConfirmationDialog';
import { cn } from '../../../shared/utils/classNames.js';

function metafield(arr) {
	let i;
	let sep;
	let ret = [];

	if (arr && arr.length) {
		i = 0;
		sep = 1 < arr.length ? ', ' : '';
		while (i < arr.length) {
			let separator = '';

			if (i < arr.length - 1) {
				separator = sep;
			}

			ret[i] = `${arr[i].title}${separator} `;

			i += 1;
		}
	}

	return ret;
}

function linkedMetafield(arr) {
	if (!arr || !arr.length) {
		return [];
	}

	const separator = 1 < arr.length ? ', ' : '';

	return arr.map((item, i) => (
		<span key={item.title}>
			{item.url ? (
				<a href={item.url} className="decoration-none text-text-link no-underline hover:text-text-link-hover">
					{item.title}
				</a>
			) : (
				item.title
			)}
			{i < arr.length - 1 ? separator : ''}
		</span>
	));
}

// Minutes may exceed 59 so a feature-length "75:30" still links.
const TIMESTAMP_PATTERN = /((\d)?\d:)?(\d)?\d:\d\d/g;

function timestampHref(timestamp) {
	const seconds = timestamp.split(':').reduce((total, part) => total * 60 + parseInt(part, 10), 0);
	const searchParameters = new URLSearchParams(window.location.search);
	searchParameters.set('t', seconds);
	return MediaPageStore.get('media-url').split('?')[0] + '?' + searchParameters;
}

function renderTimestampLinks(text) {
	const nodes = [];
	let cursor = 0;

	for (const match of text.matchAll(TIMESTAMP_PATTERN)) {
		nodes.push(text.slice(cursor, match.index));
		nodes.push(
			<a key={match.index} className="text-text-accent" href={timestampHref(match[0])}>
				{match[0]}
			</a>
		);
		cursor = match.index + match[0].length;
	}

	nodes.push(text.slice(cursor));

	return nodes;
}

function MediaButton(props) {
	return (
		<Link href={props.link} rel="nofollow" variant="primary">
			{props.label}
		</Link>
	);
}

const ABOUT_TAB = 'about';
const COMMUNITY_IMPACT_TAB = 'impact';

export default function ViewerInfoContent(props) {
	const description = props.description.trim();
	const site = useContext(SiteContext);
	const member = useContext(UserContext);
	const playlistsConfig = useContext(PlaylistsContext);
	const [saveDialogOpen, setSaveDialogOpen] = useState(false);
	// The same people the action bar offers Save To Playlist.
	const canSaveToPlaylist = Boolean(
		member?.is?.anonymous === false &&
			member.can?.saveMedia &&
			playlistsConfig?.mediaTypes?.includes(MediaPageStore.get('media-type'))
	);
	const productionCompanyContent = MediaPageStore.get('media-production-company');
	const websiteContent = MediaPageStore.get('media-website');
	const licenseContent = MediaPageStore.get('media-license-info');
	const languagesContent = metafield(MediaPageStore.get('media-languages'));
	const topicsContent = metafield(MediaPageStore.get('media-topics'));
	const contentSensitivityContent = metafield(MediaPageStore.get('media-content-sensitivity'));
	const countriesContent = linkedMetafield(MediaPageStore.get('media-countries'));
	const tagsContent = (() => {
		if (
			!PageStore.get('config-enabled').taxonomies.tags ||
			PageStore.get('config-enabled').taxonomies.tags.enabled
		) {
			return metafield(MediaPageStore.get('media-tags'));
		}
		return [];
	})();

	const categoriesContent = (() => {
		if (PageStore.get('config-options').pages.media.categoriesWithTitle) {
			return [];
		}
		if (
			!PageStore.get('config-enabled').taxonomies.categories ||
			PageStore.get('config-enabled').taxonomies.categories.enabled
		) {
			return metafield(MediaPageStore.get('media-categories'));
		}
		return [];
	})();

	let summary = MediaPageStore.get('media-summary');
	summary = summary ? summary.trim() : '';

	const hasSynopsis = '' !== summary;
	const hasMoreInformationText = '' !== description;
	const [isInfoExpanded, setIsInfoExpanded] = useState(false);
	const [isInfoClamped, setIsInfoClamped] = useState(false);
	const infoDetailsId = useId();
	const infoTextRef = useRef(null);
	const [communityImpacts, setCommunityImpacts] = useState(() => MediaPageStore.get('community-impacts'));
	const [communityImpactSubmitStatus, setCommunityImpactSubmitStatus] = useState('idle');
	const [communityImpactSubmitError, setCommunityImpactSubmitError] = useState(null);
	// Community impact notifications link to the film with ?tab=impact.
	const [openedOnImpactTab] = useState(
		() => new URLSearchParams(window.location.search).get('tab') === COMMUNITY_IMPACT_TAB
	);
	const tabsRef = useRef(null);

	useEffect(() => {
		if (openedOnImpactTab) {
			tabsRef.current?.scrollIntoView?.({ block: 'start' });
		}
	}, [openedOnImpactTab]);

	function proceedMediaRemoval() {
		MediaPageActions.removeMedia();
	}

	function onMediaDelete(mediaId) {
		PageActions.addNotification('Media removed. Redirecting...', 'mediaDelete');

		setTimeout(function () {
			const mediaData = MediaPageStore.get('media-data');
			const authorProfile = mediaData?.author_profile ?? '';
			window.location.href = site.url + '/' + authorProfile.replace(/^\//g, '');
		}, 2000);

		if (void 0 !== mediaId) {
			console.info("Removed media '" + mediaId + '"');
		}
	}

	function onMediaDeleteFail(mediaId) {
		PageActions.addNotification('Media removal failed', 'mediaDeleteFail');

		if (void 0 !== mediaId) {
			console.info('Media "' + mediaId + '"' + ' removal failed');
		}
	}

	useEffect(() => {
		MediaPageStore.on('media_delete', onMediaDelete);
		MediaPageStore.on('media_delete_fail', onMediaDeleteFail);
		return () => {
			MediaPageStore.removeListener('media_delete', onMediaDelete);
			MediaPageStore.removeListener('media_delete_fail', onMediaDeleteFail);
		};
	}, []);

	useEffect(() => {
		function syncCommunityImpacts() {
			setCommunityImpacts(MediaPageStore.get('community-impacts'));
		}

		function onCommunityImpactSaved() {
			syncCommunityImpacts();
			setCommunityImpactSubmitStatus('success');
			setCommunityImpactSubmitError(null);
		}

		// Film owners and impact managers are approved at once; anyone else's entry waits for review.
		function onCommunityImpactSubmit(uid, status) {
			onCommunityImpactSaved();
			PageActions.addNotification(
				status === 'approved' ? 'Impact added.' : 'Impact submitted for review.',
				'communityImpactSubmit'
			);
		}

		function onCommunityImpactUpdate(uid, status) {
			onCommunityImpactSaved();
			PageActions.addNotification(
				status === 'waiting_approval' ? 'Changes saved and sent for review.' : 'Changes saved.',
				'communityImpactUpdate'
			);
		}

		function onCommunityImpactSubmitFail(error) {
			setCommunityImpactSubmitStatus('error');
			setCommunityImpactSubmitError(error || { field: null, message: 'Unable to submit film impact entry.' });
		}

		function onCommunityImpactDelete() {
			syncCommunityImpacts();
			PageActions.addNotification('Impact deleted.', 'communityImpactDelete');
		}

		function onCommunityImpactDeleteFail() {
			PageActions.addNotification(
				'The impact could not be deleted. Please try again.',
				'communityImpactDeleteFail'
			);
		}

		function onCommunityImpactThank(uid, contributor) {
			syncCommunityImpacts();
			PageActions.addNotification(
				contributor ? `Thanks sent to ${contributor}.` : 'Thanks sent.',
				'communityImpactThank'
			);
		}

		function onCommunityImpactThankFail() {
			PageActions.addNotification('Your thanks could not be sent. Please try again.', 'communityImpactThankFail');
		}

		MediaPageStore.on('community_impact_submit', onCommunityImpactSubmit);
		MediaPageStore.on('community_impact_submit_fail', onCommunityImpactSubmitFail);
		MediaPageStore.on('community_impact_update', onCommunityImpactUpdate);
		MediaPageStore.on('community_impact_update_fail', onCommunityImpactSubmitFail);
		MediaPageStore.on('community_impact_delete', onCommunityImpactDelete);
		MediaPageStore.on('community_impact_delete_fail', onCommunityImpactDeleteFail);
		MediaPageStore.on('community_impact_thank', onCommunityImpactThank);
		MediaPageStore.on('community_impact_thank_fail', onCommunityImpactThankFail);
		MediaPageStore.on('loaded_media_data', syncCommunityImpacts);
		MediaPageStore.on('media_playlist_addition_completed', syncCommunityImpacts);
		MediaPageStore.on('media_playlist_removal_completed', syncCommunityImpacts);

		return () => {
			MediaPageStore.removeListener('community_impact_submit', onCommunityImpactSubmit);
			MediaPageStore.removeListener('community_impact_submit_fail', onCommunityImpactSubmitFail);
			MediaPageStore.removeListener('community_impact_update', onCommunityImpactUpdate);
			MediaPageStore.removeListener('community_impact_update_fail', onCommunityImpactSubmitFail);
			MediaPageStore.removeListener('community_impact_delete', onCommunityImpactDelete);
			MediaPageStore.removeListener('community_impact_delete_fail', onCommunityImpactDeleteFail);
			MediaPageStore.removeListener('community_impact_thank', onCommunityImpactThank);
			MediaPageStore.removeListener('community_impact_thank_fail', onCommunityImpactThankFail);
			MediaPageStore.removeListener('loaded_media_data', syncCommunityImpacts);
			MediaPageStore.removeListener('media_playlist_addition_completed', syncCommunityImpacts);
			MediaPageStore.removeListener('media_playlist_removal_completed', syncCommunityImpacts);
		};
	}, []);

	function clearCommunityImpactSubmitError() {
		setCommunityImpactSubmitError(null);
		if (communityImpactSubmitStatus === 'error') {
			setCommunityImpactSubmitStatus('idle');
		}
	}

	useLayoutEffect(() => {
		const infoText = infoTextRef.current;

		if (!infoText || !hasMoreInformationText || isInfoExpanded) {
			return undefined;
		}

		function measureInfoClamp() {
			setIsInfoClamped(infoText.scrollHeight > infoText.clientHeight + 1);
		}

		measureInfoClamp();
		window.addEventListener('resize', measureInfoClamp);

		const resizeObserver = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measureInfoClamp) : null;

		if (resizeObserver) {
			resizeObserver.observe(infoText);
		}

		return () => {
			window.removeEventListener('resize', measureInfoClamp);
			resizeObserver?.disconnect();
		};
	}, [description, hasMoreInformationText, isInfoExpanded]);

	const authorLink = formatInnerLink(props.author.url, site.url);
	const authorThumb = formatInnerLink(props.author.thumb, site.url);

	let licenseValue;
	if (null !== licenseContent && '' !== licenseContent) {
		licenseValue = (
			<div className="inline-flex flex-col">
				<a href={licenseContent.url} title={licenseContent.title} target="_blank" rel="nofollow">
					<span>
						<img src={licenseContent.thumbnail} alt="" />
					</span>
				</a>

				<Text as="span" variant="body-12" color="meta">
					{licenseContent.title}
				</Text>
			</div>
		);
	} else {
		licenseValue = <span>All rights reserved.</span>;
	}

	const metaFields = [
		languagesContent.length && {
			title: languagesContent.length > 1 ? 'Languages' : 'Language',
			value: languagesContent,
		},
		countriesContent.length && {
			title: 1 < countriesContent.length ? 'Countries of origin' : 'Country of origin',
			value: countriesContent,
		},
		props.yearProduced && { title: 'Year produced', value: props.yearProduced },
		null !== productionCompanyContent &&
			'' !== productionCompanyContent && {
				title: 'Production company',
				value: productionCompanyContent,
			},
		websiteContent && {
			title: 'Website',
			value: (
				<a
					href={websiteContent}
					target="_blank"
					rel="noreferrer noopener"
					className="decoration-none text-text no-underline"
				>
					{websiteContent}
				</a>
			),
		},
		topicsContent.length && {
			title: 1 < topicsContent.length ? 'Topics' : 'Topic',
			value: topicsContent,
		},
		contentSensitivityContent.length && {
			title: 'Content Sensitivity',
			value: contentSensitivityContent,
		},
		categoriesContent.length && {
			title: 1 < categoriesContent.length ? 'Categories' : 'Category',
			value: categoriesContent,
		},
		tagsContent.length && {
			title: 1 < tagsContent.length ? 'Tags' : 'Tag',
			value: tagsContent,
		},
		MediaPageStore.get('display-media-license-info') && {
			title: null !== licenseContent && '' !== licenseContent ? 'License' : 'Copyright',
			value: licenseValue,
		},
	].filter(Boolean);

	return (
		<UserConsumer>
			{(user) => (
				<div ref={tabsRef} className="py-8 px-4 md:px-0">
					<TabView
						defaultSelectedTab={openedOnImpactTab ? COMMUNITY_IMPACT_TAB : ABOUT_TAB}
						tabMode="wrap"
						listClassName="rounded-none rounded-tl-ds-8 rounded-tr-ds-8"
						triggerClassName="rounded-none py-3 px-size-24 text-neutral-50 aria-selected:text-text dark:aria-selected:text-neutral-50"
						triggerSelectedColor="bg-bg-surface"
						panelClassName="mt-0 p-0 bg-bg-surface rounded-b-ds-8"
					>
						<TabContent title="ABOUT THE FILM & MAKER" value={ABOUT_TAB}>
							<div className="p-4">
								{(void 0 === PageStore.get('config-media-item').displayAuthor ||
									null === PageStore.get('config-media-item').displayAuthor ||
									!!PageStore.get('config-media-item').displayAuthor) && (
									<>
										<div>
											<MediaAuthorBanner
												link={authorLink}
												thumb={authorThumb}
												name={props.author.name}
												published={props.published}
												isManager={props.author.isManager}
												isTrusted={props.author.isTrusted}
											/>
										</div>

										{(hasSynopsis || hasMoreInformationText || metaFields.length) && (
											<div className="mt-6 border-b border-b-border" />
										)}
									</>
								)}

								{hasSynopsis && (
									<div className="media-content-summary mt-6 flex flex-col gap-3">
										<Text variant="h6-medium" className="m-0">
											Short Description
										</Text>

										<div className="relative">
											<Text variant="body-16" className="m-0 wrap-break-word">
												<LinkifiedText text={summary} renderText={renderTimestampLinks} />
											</Text>
										</div>
									</div>
								)}

								{hasMoreInformationText && (
									<>
										<div className="media-content-summary mt-6 flex flex-col gap-3">
											<Text variant="h6-medium" className="m-0">
												More Information and Credits
											</Text>

											<div className="relative">
												<Text
													ref={infoTextRef}
													id={infoDetailsId}
													variant="body-16"
													className={cn(
														'm-0 whitespace-pre-wrap wrap-break-word',
														!isInfoExpanded && 'line-clamp-4'
													)}
												>
													<LinkifiedText
														text={description}
														renderText={renderTimestampLinks}
													/>
												</Text>

												{!isInfoExpanded && isInfoClamped && (
													<Text
														as="button"
														action="text-button"
														variant="body-14-bold"
														color="accent"
														type="button"
														aria-controls={infoDetailsId}
														aria-expanded="false"
														onClick={() => setIsInfoExpanded(true)}
														className="inline align-baseline"
													>
														READ MORE
													</Text>
												)}

												{isInfoExpanded && (
													<Text
														as="button"
														action="text-button"
														variant="body-14-bold"
														color="accent"
														type="button"
														aria-controls={infoDetailsId}
														aria-expanded="true"
														onClick={() => setIsInfoExpanded(false)}
														className="inline align-baseline"
													>
														READ LESS
													</Text>
												)}
											</div>
										</div>
									</>
								)}

								{(hasMoreInformationText || hasSynopsis) && metaFields.length > 0 && (
									<div className="mt-6 border-b border-b-border" />
								)}

								<div className="block">
									{metaFields.length > 0 && (
										<div className="flex flex-col gap-3 mt-6">
											{metaFields.map((field) => (
												<MediaMetaField
													key={field.title}
													title={field.title}
													value={field.value}
												/>
											))}
										</div>
									)}

									{(user.can.editMedia || user.can.editSubtitle || user.can.deleteMedia) && (
										<div className="flex flex-row flex-wrap mt-6 gap-4">
											{user.can.editMedia && (
												<MediaButton
													link={MediaPageStore.get('media-data').edit_url}
													label="EDIT MEDIA"
												/>
											)}

											{user.can.editSubtitle &&
												'video' === MediaPageStore.get('media-data').media_type && (
													<MediaButton
														link={MediaPageStore.get('media-data').edit_url.replace(
															'edit?',
															'add_subtitle?'
														)}
														label="EDIT SUBTITLE"
													/>
												)}

											<Dialog>
												<DialogTrigger>
													<Button variant="primary">DELETE MEDIA</Button>
												</DialogTrigger>

												<ConfirmationDialogContent
													title="Media removal"
													subtitle="You're willing to remove media permanently?"
													aria-label="Media removal confirmation"
													actions={
														<>
															<DialogClose>
																<Button type="button" variant="tertiary">
																	CANCEL
																</Button>
															</DialogClose>
															<DialogClose>
																<Button
																	type="button"
																	variant="primary"
																	onClick={proceedMediaRemoval}
																>
																	PROCEED
																</Button>
															</DialogClose>
														</>
													}
												/>
											</Dialog>
										</div>
									)}
								</div>
							</div>
						</TabContent>
						<TabContent title="COMMUNITY IMPACT" value={COMMUNITY_IMPACT_TAB}>
							<div className="rounded-b-ds-8 bg-bg-surface p-4">
								<CommunityImpactSection
									entries={communityImpacts}
									canAdd={user?.is?.anonymous === false}
									submitStatus={communityImpactSubmitStatus}
									submitError={communityImpactSubmitError}
									onSubmitErrorClear={clearCommunityImpactSubmitError}
									onAddImpact={(formValues) => {
										setCommunityImpactSubmitStatus('submitting');
										setCommunityImpactSubmitError(null);
										MediaPageActions.submitCommunityImpact(formValues);
									}}
									onEditImpact={(entry, formValues) => {
										setCommunityImpactSubmitStatus('submitting');
										setCommunityImpactSubmitError(null);
										MediaPageActions.updateCommunityImpact(entry.uid, formValues);
									}}
									onDeleteImpact={(entry) => MediaPageActions.deleteCommunityImpact(entry.uid)}
									onThankImpact={(entry) => MediaPageActions.thankCommunityImpact(entry.uid)}
									onAddToPlaylist={canSaveToPlaylist ? () => setSaveDialogOpen(true) : undefined}
								/>
							</div>
						</TabContent>
					</TabView>
					{canSaveToPlaylist ? (
						<SaveToPlaylistDialog open={saveDialogOpen} onOpenChange={setSaveDialogOpen} />
					) : null}
				</div>
			)}
		</UserConsumer>
	);
}
