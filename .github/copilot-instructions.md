
# Fantasy Football Buzz - BAIS 6100 Text Analytics

## Project Objective

Determine whether offseason fantasy football discussion
on Reddit predicts NFL player performance relative to
preseason average draft position (ADP).

Investigate whether predictive value differs between
coach statements, reporter observations, and fan opinions.

## Data Sources

- Reddit: r/fantasyfootball and r/DynastyFF
- Reddit collection: Arctic Shift API
- Preseason expectations: Yahoo Fantasy ADP
- NFL performance: nflreadpy and nflverse
- Primary analysis seasons: 2023-2025

## Course Alignment

Prioritize techniques taught in BAIS 6100 Text Analytics.

- Python lists and pandas DataFrames
- String processing and regular expressions
- Text cleaning and tokenization
- NLTK stopwords and Snowball stemming
- Unigrams, bigrams, and trigrams
- AFINN, TextBlob, and VADER sentiment analysis
- Sentiment visualization
- Timestamp alignment
- CountVectorizer and TfidfVectorizer
- Document-term matrices (DTM)
- Cosine similarity
- Sparse linear models
- L1-regularized logistic regression
- Cross-validation
- Accuracy and ROC AUC
- Word embeddings and large language models when justified

## Python Coding Standards

- Use Python 3.13 and the existing .venv environment.
- Prefer straightforward, readable Python code.
- Use pandas for data manipulation.
- Use matplotlib and seaborn for visualization.
- Use scikit-learn for machine learning.
- Include comments explaining important steps.
- Explain unfamiliar functions and parameters.
- Avoid unnecessary classes and complex abstractions.
- Prefer Jupyter notebooks for analytical work.
- Use relative file paths rather than machine-specific paths.
- Do not install additional packages without approval.

## Exploratory Data Analysis

Include the following where applicable:

- Dataset dimensions and column descriptions
- Missing values and duplicate observations
- Text character-length distributions
- Most frequent unigrams, bigrams, and trigrams
- Sentiment distributions
- Discussion volume by player and season
- Relationships between sentiment, ADP, and performance

## Text Processing

- Preserve original text alongside cleaned text.
- Document all text preprocessing decisions.
- Preserve negation, capitalization, and punctuation
  when applying VADER to original text.
- Use appropriate cleaning for document vectorization.
- Consider football-specific terminology and slang.
- Validate sentiment scores against manually reviewed examples.
- Do not assume general sentiment equals player-specific hype.

## Modeling and Evaluation

- Prevent data leakage and look-ahead bias.
- Use only information available before the prediction cutoff.
- Align player identifiers and seasons across datasets.
- Consider player-season as the primary observation unit.
- Fit vectorizers on training data only.
- Use transform() for validation and testing data.
- Compare text-based models against an ADP-only baseline.
- Prefer chronological train/test splits when feasible.
- Use random_state=2021 where randomization is appropriate.
- Report relevant evaluation metrics.
- Explain model limitations and assumptions.
- Do not claim causation from predictive relationships.

## Collaboration

- Preserve Matt's original data collection scripts.
- Explain proposed changes before modifying existing scripts.
- Use development branches for new work.
- Do not automatically commit or push changes.
- Do not delete or overwrite raw datasets.
- Never expose API credentials or authentication tokens.

## Course Reference Materials

The references/ directory is intended for course materials
that are permitted for use in this environment.

When authorized reference materials are available:

- Prioritize the professor's examples and methodologies.
- Follow the coding conventions used in class.
- Identify relevant lecture topics when explaining code.
- Distinguish course methods from additional techniques.
- Do not invent content from unavailable reference files.

## Final Deliverables

- Well-commented Jupyter notebooks
- Research question and data description
- Exploratory data analysis
- Explanation of techniques and tools
- Analysis and findings
- Model evaluation and limitations
- Final written report
- Presentation slides

Do not include raw datasets, credentials, or restricted
course materials in the final GitHub submission.
