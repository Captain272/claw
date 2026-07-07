var solution = function(k) {
    const WEEK = 10080;
    const counts = new Map();   // remainder -> how many seen so far
    let pairs = 0;

    for (let i = 0; i < k.length; i++) {
        const r = ((k[i] % WEEK) + WEEK) % WEEK;        // remainder of this duration
        const need = (WEEK - r) % WEEK;                  // remainder that completes a full week
        pairs += counts.get(need) || 0;                  // every earlier elem with `need` forms a valid pair
        counts.set(r, (counts.get(r) || 0) + 1);
    }

    return pairs;
};

// --- local tests ---
console.log(solution([5040, 5040, 6000, 10080, 10080])); // 2
console.log(solution([30240, 20160, 10080, 5]));         // 3
