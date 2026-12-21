const NOTIFICATION_BADGES = {
	comment: { icon: 'commentBlue', bgClass: 'bg-bg-info-strong' },
	reply: { icon: 'commentBlue', bgClass: 'bg-bg-info-strong' },
	mention: { icon: 'commentBlue', bgClass: 'bg-bg-info-strong' },
	like: { icon: 'thumbsUpRed', bgClass: 'bg-bg-danger-strong' },
	added_to_playlist: { icon: 'addedFavorite', bgClass: 'bg-bg-secondary-strong' },
	follow: { icon: 'followUser', bgClass: 'bg-bg-info-strong' },
	new_media: { icon: 'recentlyUpload', bgClass: 'bg-bg-chrome-hover' },
};

export function getBadgeForType(type) {
	return NOTIFICATION_BADGES[type] ?? null;
}

// Community impact cards draw the impact's category badge instead of a type badge.
const IMPACT_NOTIFICATION_TYPES = new Set([
	'impact_moderation',
	'impact_on_film',
	'impact_film_change',
	'impact_reviewed',
	'impact_removed',
	'impact_thanked',
]);

export function isImpactNotification(type) {
	return IMPACT_NOTIFICATION_TYPES.has(type);
}
