SELECT g.name, AVG(r.rating) AS avg_rating, COUNT(*) AS rating_count
FROM genres g
JOIN movie_genres mg ON mg.genre_id = g.genre_id
JOIN movies m ON m.movie_id = mg.movie_id
JOIN ratings r ON r.movie_id = m.movie_id
GROUP BY g.name
HAVING COUNT(*) > 1000
ORDER BY avg_rating DESC;
