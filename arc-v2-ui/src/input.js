// Command input handler

const commandInput = document.getElementById('command-input');
const statusText = document.getElementById('status-text');

// Auto-focus input when window is shown
window.arcAPI.onWindowShown(() => {
    commandInput.focus();
});

// Handle command submission
commandInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
        const command = commandInput.value.trim();

        if (command) {
            handleCommand(command);
            commandInput.value = '';
        }
    }

    // Close window on Escape
    if (event.key === 'Escape') {
        window.arcAPI.closeWindow();
    }
});

function handleCommand(command) {
    console.log('Command submitted:', command);

    // Set executing state
    window.arcCore.setExecutingState();

    // Show status
    showStatus(`executing: ${command}`, 'executing');

    // Send command to ARC engine
    window.arcAPI.sendCommand(command);
}

// Listen for ARC responses
window.arcAPI.onResponse((response) => {
    console.log('ARC Response:', response);

    // Parse response and update state
    if (response.includes('✓') || response.includes('launched') || response.includes('opened')) {
        showStatus(response, 'success');
        window.arcCore.setCompleteState();
    } else if (response.includes('not found') || response.includes('error')) {
        showStatus(response, 'error');
        window.arcCore.setErrorState();
    } else {
        // Generic response
        showStatus(response, 'executing');

        // Return to idle after delay
        setTimeout(() => {
            window.arcCore.setIdleState();
        }, 2000);
    }
});

function showStatus(message, type = 'executing') {
    statusText.textContent = message;
    statusText.className = 'status-text visible';

    if (type === 'success') {
        statusText.classList.add('success');
    } else if (type === 'error') {
        statusText.classList.add('error');
    }

    // Hide status after 3 seconds
    setTimeout(() => {
        statusText.classList.remove('visible');
    }, 3000);
}

// Focus input on load
window.addEventListener('load', () => {
    commandInput.focus();
});
