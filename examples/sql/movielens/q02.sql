SELECT m.movie_id, m.title, r.rating, r.rated_at
FROM users u
JOIN ratings r ON r.user_id = u.user_id
JOIN movies m ON m.movie_id = r.movie_id
WHERE u.user_id = 42 AND r.rating >= 4.5;
